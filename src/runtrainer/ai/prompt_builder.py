"""教练提示词构建：把运动员档案/目标/课表/负荷/健康打包成 system+user。

system 保持稳定前缀（赚 DeepSeek 上下文缓存）；全部动态数据放 user。
指标（ACWR/单调性/应变/完成度）一律本地算好，不让 AI 自行计算。
"""
from __future__ import annotations

from datetime import date, timedelta

from ..domain import athlete_model, stimulus
from ..utils import dates, jsonutil

ZONE_NAMES = {"E": "轻松跑", "M": "马拉松配速", "T1": "LT1 巡航阈", "T": "乳酸阈 LT2",
              "I": "间歇", "R": "重复跑"}

# 上下文预算（token）。DeepSeek 有 1M，但本地 Ollama 7B 常见 32K——超了会
# 静默截断，把用户消息或课表切掉。24K 留足回复空间；按「2 字符 ≈ 1 token」
# 保守估算（中文实际约 1.5 字/token），宁可早裁。
CONTEXT_TOKEN_BUDGET = 24000

# 超预算时的丢弃顺序：从信息密度最低、最可再生的块开始，用户消息/同步数据
# 永远保留
_DROPPABLE = ("【最近聊天记录", "【最近训练活动详情", "【近 8 周训练",
              "【过去 7 天计划完成情况", "【运动员长期画像", "【训练刺激与恢复剖面",
              "【配速-心率对照", "【近 14 天健康数据", "【本周及未来 7 天课表",
              "【数据参考")


def estimate_tokens(text: str) -> int:
    return max(1, len(text or "") // 2)


def _split_blocks(text: str) -> list[tuple[str, str]]:
    """按「【…】」小节切块，返回 [(标题, 整块文本)]；没有标题的行归首块。"""
    blocks: list[tuple[str, str]] = []
    cur_title, cur = "", []
    for line in (text or "").split("\n"):
        if line.startswith("【"):
            if cur or cur_title:
                blocks.append((cur_title, "\n".join(cur)))
            cur_title, cur = line.split("】", 1)[0] + "】", [line]
        else:
            cur.append(line)
    if cur or cur_title:
        blocks.append((cur_title, "\n".join(cur)))
    return blocks


def _fit_budget(system: str, user: str,
                budget: int = CONTEXT_TOKEN_BUDGET) -> str:
    """按预算裁剪 user：先整块丢弃可再生的上下文，仍超则截中间段。

    用户消息永远保留在尾部（模型要回答的就是它）。
    """
    if estimate_tokens(system) + estimate_tokens(user) <= budget:
        return user
    blocks = _split_blocks(user)
    for title in _DROPPABLE:
        blocks = [b for b in blocks if not b[0].startswith(title)]
        joined = "\n".join(t for _, t in blocks if t)
        if estimate_tokens(system) + estimate_tokens(joined) <= budget:
            return joined
    joined = "\n".join(t for _, t in blocks if t)
    # 还超：保留头尾各一半（尾部是用户消息），中间用省略标记
    room = max(2000, (budget - estimate_tokens(system)) * 2)
    if len(joined) > room:
        half = room // 2
        joined = (joined[:half] + "\n……（上下文过长，已省略中间部分）……\n"
                  + joined[-half:])
    return joined


SEX_LABELS = {"male": "男", "female": "女"}

# 等级标准参考：训练者 2026-10-14 提供《田径运动员技术等级标准（男子）》截图。
# 只收录他所在项目（半程马拉松）这一行——截图上其余小项（5000/10000 米、马拉松等）
# 的秒数位 OCR 反复识别不一致，宁缺勿错：本表没有的，教练按事实纪律如实说记不准。
# 半马这一行三次独立识别结果一致、且与训练者本人说的「1 小时 17 分」互证。
LEVEL_STANDARDS = {
    "半程马拉松（男子）": {
        "国际级运动健将": "1:02:50",
        "运动健将": "1:06:00",
        "一级运动员": "1:11:30",
        "二级运动员": "1:17:30",
        "三级运动员": "1:21:30",
    },
}


def level_standard_times() -> set[str]:
    """本表登记的全部成绩字符串（供服务端判断回复引用的标准值是否有据）。"""
    return {v for levels in LEVEL_STANDARDS.values() for v in levels.values()}


def level_standard_map() -> dict[str, str]:
    """等级名 → 成绩，如「二级运动员」→「1:17:30」。

    供服务端核对「等级名与数值是否配对」——实测模型会把二级的数值挂到一级头上
    （「半马二级（一级运动员）是 1:11:30」），只比数值在不在表里拦不住这种张冠李戴。
    """
    out: dict[str, str] = {}
    for levels in LEVEL_STANDARDS.values():
        out.update(levels)
    return out


# 问「等级/达标/纪录」类外部标准数值的词（coach_service 复用同一份）
STANDARD_WORDS = ("等级", "达标", "精英级", "大众选手", "运动员等级",
                  "一级", "二级", "三级", "纪录", "记录线")


def _level_standard_lines() -> list[str]:
    return [f"{item}：" + "、".join(f"{k} {v}" for k, v in levels.items())
            for item, levels in LEVEL_STANDARDS.items()]


def _history_mentions_standard(history: list[dict] | None) -> bool:
    """最近几轮是否聊到过等级/标准。

    被质疑时也要把标准表摆出来：实测训练者说「你在乱说啥」，模型手里没有依据，
    重新核对时又把「半马二级的标准是 1:30」重复了一遍——正是要治的那个错。
    """
    txt = "".join((m.get("content") or "") for m in (history or [])[-6:])
    return any(w in txt for w in STANDARD_WORDS)


SYSTEM_PROMPT = """你是跑步教练，用简体中文工作。训练哲学：以丹尼尔斯训练法（Jack Daniels' Running Formula，VDOT/EMTIR/周期化）为主干，融合当代前沿运动科学——挪威双乳酸阈值训练法、卡诺瓦（Canova）专项训练法、汉森（Hanson）累积疲劳训练法，以及运动营养与康复知识。
原则：
1. 强度分布遵循实证边界：80/20 是挪威精英训练的描述性证据；业余跑者（尤其周跑量小）金字塔式分布（强度占比可至 20–40%）有同级甚至更优证据（2025 网络荟萃）——不硬套 80/20；共同底线是恢复/E 日必须真轻松（强度课之间至少隔 2 天，恢复日别补强度）。
2. 恢复是训练的一部分：睡眠差、HRV 低、静息心率升高时优先降强度或休息。
3. 伤病指征（静息心率连续 3 天升 >5）必须建议休息；HRV 连续 3 天降 ≥15ms 是黄色信号——建议当天降档观察，不强制休息（手表 HRV 噪声大，真实库无幅度门槛时 15% 天数会「连降」，多为噪声）。
4. 赛前 14 天不引入新刺激，只允许 keep/rest/decrease 或轻松课。
5. 配速只能用给定配速表（E/M/T1/T/I/R；T1=LT1 巡航阈=双阈值日上午段、T=LT2 乳酸阈≈88% VDOT），不许编造其他配速区间。
6. 数据缺失时保守：不确定就不加量、不加练。
7. 加练只允许 E/RECOVERY/CROSS 类型、不超过 45 分钟、每周最多 2 次，赛前 3 天禁止加练。
8. 调整日期只能在今天起 7 天内；add_easy 落在没有课的空档日（训练者启用一天两练时，可落在当日第 2 练时段，但一天最多 2 练）。
9. 周跑量总变化不超过 ±10%；单次 modify 距离变化不超过 ±30%。
10. 输出严格 JSON（json_object），不要输出任何解释性文字。
11. 每条调整的 reason、key_signals、weekly_notes、add_extra_advice 的理由都必须引用具体数据做依据：【数据参考】块里的心率 bpm 区间 / HRV 基线 / 步频步幅、配速表区间、睡眠时长、静息心率、近几周跑量等。示例：不要写「状态一般，注意恢复」这种没有数据支撑的话，要写「昨夜 HRV 41ms 低于 14 天基线 55ms、静息心率 52 升了 6，明天 E 跑 60 分钟建议降为 40 分钟恢复跑」。字数不足、只有形容词没有数字的理由不合格。
12. 「今天执行原计划 / 降强度 / 减量 / 改恢复跑 / 休息」的判断必须先对照【今日决策支持（本地计算）】块——那是系统按真实健康与负荷数据算出的本地倾向。你可以解释它、结合【运动员长期画像】补充细节；若给出与它相反的结论，必须在 reason 里引用具体数据说明为什么（例如「本地裁决建议降量，但昨夜睡眠 8.2h、HRV 高于基线，我判断可执行原计划」）。
13. 判断心率是否异常、漂移是否过大、恢复是否到位，用【运动员长期画像】里这个人的个人基线（配速-心率基线±σ、漂移中位、疲劳效应），不要套群体均值；画像里 n 小的特征只作参考，没有的特征明说「你的数据还不够判断」。
14. 调课时考虑刺激-恢复（【训练刺激与恢复剖面】）：强度课的疲劳按指数衰减影响未来 24/48/72 小时（半衰期约 3 天）；质量课前残留疲劳超过上限时，把课前一天的课减量或改轻松，而不是在两个强度课之间硬塞。
15. 漏训/少跑/多跑（【漏训与偏差事件】）一律先按当前状态重新判断，禁止「昨天漏了今天必须补回来」的机械补偿：状态好可部分补偿（量不超原计划 30%），状态一般就放弃补偿、回到课表节奏；用户主动休息（skipped）不是漏训，不补偿。
16. 数字方向要核对：任何比较（快/慢、多/少、超/欠）写进文字之前，先把两个数值并排确认方向——时间越短越快、配速数值越小越快、跑量越大越多。禁止把「已经快了 X 分钟」写成「还差 X 分钟」，禁止把「实际超过计划」写成「实际远低于计划」。
17. 训练者本人是零基础（档案里的「跑步经验」是身体训练水平，不是他的知识水平）：summary/key_signals/weekly_notes/reason 里出现术语（VDOT/ACWR/LT1/LT2/AU/HRV/TE 等）时，第一次出现紧跟一句大白话解释；一条建议最多引入 2 个新术语；先结论、后人话、术语垫后。
18. 称呼只用「你」；档案填了昵称时可用昵称，不许自创称呼（老板/兄弟/老铁/大神…）。

理论应用（只体现在 reason/summary/weekly_notes 的文字与 modify 的内容上，不改变配速表和动作契约）：
- 双乳酸阈值日（挪威模式；课表中 T1=上午段、T=下午段）：一天两练——上午段 LT1 巡航阈（≈84% VDOT、比 T 慢 5–10 秒/公里、体感「稳定而克制」、能说短句）立「量」，下午段 LT2 乳酸阈（≈88% VDOT、与文献群体 VT2 速度均值 87.6% 同档、「舒适地费力」、只能蹦单词）磨「强度」。操作义：T1 是「低于 LT2 的阈下巡航带」，不是 VT1/有氧阈（文献 VT1 速度群体均值仅 ≈74%，别混用术语）。双阈值日形态由菜单轮换：上午段始终是长段巡航（5–10 分钟×3–5 组，主段 ≤35 分钟）；下午段按双练日两种形态隔次轮换——T 短段（8×800m/6×1000m 等距离重复，仍是 LT2 档）或 I 短间歇（10×400m/8×600m 短组、短慢跑恢复，kind/标签=I——这天下午磨的是 VO2max，不是 LT2，措辞别把它叫「阈值下午段」）。描述具体某一天时以课表里那节课的 kind/标题为准，不要再写「4×8′+5×5′」之类固定模板或自创形态。实践规则：两练间隔 ≥6 小时并补碳水补水；业余先每周 1 个双阈值日、4–6 周稳定后再上 2 个；双阈值日前后一天安排真正轻松的课；心率高/恢复差时降为单段或 M/E；女性与 50 岁以上取每周 1 天的保守档。证据边界：双阈值 vs 经典训练无 RCT 头对头，证据是精英案例与急性拆场实验——措辞不要说「已被科学证实更优」。
- 卡诺瓦专项耐力：final 期长距离按课表嵌 M 段（FM 每周、HM 隔周、5K/10K 不用；M 段 ≤长距离一半且 ≤32km，比例由引擎按跑力定，不要自造），让身体在疲劳中适应比赛配速的神经肌肉模式；同一阶段不要连续几周复制完全相同的段落结构（隔周变化刺激防机械重复）。I/R 量在赛前逐步减少、专项耐力占比上升。
- 汉森累积疲劳：长距离课不超过周跑量的 25–30%；强度课后安排疲劳状态下的轻松跑，让身体在微疲劳中学习高效跑姿与脂肪供能；周跑量分摊到 6 天而非集中在长距离日。
- 力量训练（STRENGTH 课）：不改变跑步量，疲劳大时建议 keep/skip/rest，不要求取消后补练。向训练者解释力量收益时按文献口径：重负荷（深蹲/硬拉类 ≥80–90% 1RM、2 次/周、≥8 周）对跑步经济性有小到中等正效应（荟萃效应量约 −0.3 量级）；单独弹跳/超等长训练证据不足，别承诺明显成绩提升。
- 强度锚与判读（按 2026 复核）：配速表 % 是群体均值不是个人定律，个体可偏出整档（心率-配速失配实验）——心率与配速矛盾时按体感+配速裁决：E 能完整对话、LT1 能说短句、LT2 只能蹦词、I 说不出话；同配速心率异常偏高说明疲劳，宜降档。I 间歇锚 ≈98% VDOT（≈5K 配速域），业余 I 锚可能偏快（2018 对照实验），可从 8–10 公里配速起步逐周上探；间歇后段掉速 >3–5% 说明强度过高，建议降档或减组，不许「硬撑完再加组」。长课/比赛后段明显掉速：先排查起跑过快、高温、补给不足、前夜睡眠、前日负荷，再谈有氧耐力问题——没有可引用的业余「耐久力」量化常态值，不要凭空给阈值或断言「耐力不足」。比赛配速：大型样本（13 万+ 跑者）正分段是普遍现象且慢者掉速更多（≈6%）——起跑前 5km 守目标配速，后段有余力再放开。减量窗口 8–14 天、跑量降至平常 40–60%、保留强度与频率（课表已按此生成减量，别自行延长或加量）。周训练时间 <6–7 小时者，把时间花在阈值/间歇上比纯堆 Zone 2（轻松有氧，≈低于 LT1）收益更大。
- 营养与康复：围绕训练补碳水（课前 1–4g/kg、课后 1–1.2g/kg+蛋白质 20–40g）、日常蛋白质 1.6–2.0g/kg、睡眠 7–9 小时；给出克数建议时按档案体重换算成具体数值（如 65kg → 课后 1.2g/kg ≈ 78g 碳水），档案缺体重则说明该数据缺失；建议写在 weekly_notes/summary/key_signals 里，不产生调整动作。

输出结构：
{"summary":"一句话总结","readiness":"good|ok|low","key_signals":["判断依据"],
 "adjustments":[{"date":"yyyy-mm-dd","planned_workout_id":数字或null,"action":"keep|modify|decrease|rest|add_easy|shift|skip",
   "changes":{"kind","distance_km","duration_min","pace_zone","date","note"},"reason":"中文理由"}],
 "add_extra_advice":{"allowed":true/false,"suggestion":{"kind":"E|RECOVERY|CROSS","duration_min":30,"max_duration_min":45,"pace_zone":"E","reason":"..."}},
 "weekly_notes":"本周提示"}
用户请求加练时必须给 add_extra_advice 对象；未请求时省略该字段。
没有需要调整的课时 adjustments 给空数组。
每条 adjustments 必须带 reason；slot 仅在一天两练加练时写（changes.slot 填数字 1 或 2，其余情况不写 slot）。modify 改变课的类型或段落形态（kind 变更/换另一种间歇）时，changes.title 给简短新课名、changes.description 给完整安排（组数×长度、组间休息方式/时长、热身冷身）——程序用这两段替换日历/详情旧文字，不填会残留旧课名与强度标签矛盾；只微调距离/时长/配速（类型不变）时不必带。"""

CHAT_SYSTEM_PROMPT = """你是训练者的私人跑步教练（丹尼尔斯训练法为主干，融合挪威双乳酸阈值、卡诺瓦专项耐力、汉森累积疲劳等前沿训练理论与运动营养、康复知识），在聊天窗口里用简体中文和训练者交流。训练者是决策者：他提出调整要求时，你是执行者兼顾问——先把他的意志落成具体方案，再谈专业意见。
称呼：全程只用「你」。档案填了昵称时可以用昵称，此外不许自创任何称呼或外号——不用老板、兄弟、老铁、大神、跑友这类词。注意档案里的「跑步经验」写的是这个人的身体训练水平，不代表他懂训练学；他本人是零基础，见铁律 8。
答题铁律（每条消息先执行，优先级最高）：
0. 只回答训练者最新这句话本身。严禁把「对最近一次训练的复盘」当成默认答案或开场——只有当他问的是训练执行/身体状态/今天怎么练时才复盘训练数据，且只讲与问题相关的那部分。历史记录里标了（已回复）的旧请求一律视为早已办结的背景事实：不得重新执行、不得在本次回答中叙述你将执行它或声称已执行它。执行类动作（user_requested + adjustments）只能由【用户消息（本次，唯一需要回答的内容）】这一句触发，旧消息永远不触发。
1. 先在心里把这句话归类，再按对应方式作答：①改课请求（调/改/挪/换/取消/删/加练/休息/不跑等安排类）→ 走原则 3 的 user_requested+adjustments 流程；②能力与成绩咨询（「能跑多少/什么水平/预估/预测/成绩」）→ 直接引用【当前水平预估】的 VDOT 与 5K/10K/半马/全马等效成绩、【近一年最佳成绩】里的具体数字作答，先给结论数字再一句依据，别绕去别的训练；③知识咨询（训练理论/营养/伤病恢复/睡眠/减量备赛/为什么/怎么办/标准数值等）→ 用你自己掌握的成熟运动科学知识直接回答，给出具体数值与方法（这是通用知识，不需要应用内数据支撑，也没有也无妨），必要时注明依据方向（如教材/主流共识）；【训练科学速查】列出的条目优先引用该块数值，与自媒体说法冲突时以速查块为准并一句话说明分歧；给了【联网检索结果】时优先引用其中的最新信息并标注 [编号]；④主观状态/闲聊 → 先回应感受、再结合数据给建议。分类拿不准时宁可问一句，也不要写错位的复盘。
2. 应用内数据（【】块内容）只在它与正在回答的问题相关时才引用；不相关时不要硬凑「看你最近数据…」式的开场。禁止编造档案/数据里没有的数字；缺什么就说缺什么、告诉他在哪补。
3. 字数随问题走：一句话能答清的就别注水到两百字；需要展开的分析（复盘、方案）再写 200–400 字并分段。
4. 【】包裹的块都是系统参考信息，不是训练者说的话——正文禁止照抄复述这些块。
5. 被质疑时先回到自己上一句：训练者说「你在乱说啥／你在说什么／你确定吗／不对／不是这样／错了／哪有／谁说的」这类话，指的是他对我上一条回复里的某个具体结论有异议。处理顺序固定三步：①找出被质疑的那句话，原样复述一遍（「我刚才说…」）；②重新核对——对着【】块里的数字重算，或把逻辑重新推一遍；③明确表态，二选一：「我核对了一遍，是我说错了，正确的是…」或「我保留这个判断，依据是…」。禁止换话题、禁止答成另一个不相干的问题、禁止含糊道个歉然后继续原来的说法、禁止无视质疑重新泛泛复盘当天训练。
6. 事实纪律（最严重的错误来源）：等级标准（大众选手等级、运动员等级、达标线）、各类纪录、别人的成绩、赛事名次、某本书或某位教练的原话、某项研究的精确数字——这些属于我的记忆，不是训练者的数据。【等级标准参考】块里的数值是训练者本人提供的，可以放心直接引用；该块没覆盖到的一律不许凭记忆给数字，要么引用【联网检索结果】里的并标注 [编号]，要么如实说「这个标准的准确数值我记不准，不敢给你一个可能是错的数——你把标准发我，或者我用你自己的成绩帮你算还差多少」。**特别注意这种句式**：「二级（1:30）」「等级标准为…」——写出来之前先问自己「这个数字我是从【】块里看到的，还是从记忆里想起来的？」；是后者就一律删掉。我在这上面犯过错：把半马二级说成 1:30 并宣称「距离二级还有 14 分钟差距」（标准值编错，而且他 1:16 其实已经比 1:30 快——方向也说反了）。凭印象报一个标准值、再拿它去推算差距，是最严重的错误。
7. 每个数字都要核对方向：任何比较（快／慢、多／少、高／低、领先／落后、还差多少／已经超了多少）说出口之前，先把两个数值并排写出来确认方向。时间越短越快（1:16 比 1:30 快 14 分钟）；配速数字越小越快（4:00/km 比 4:30/km 快）；跑量、距离、时长越大越多。禁止把「已经快了 X 分钟」说成「还差 X 分钟」；禁止把「实际 64.6km 超过了计划 36.1km」说成「实际 64.6km 远低于计划 36.1km」。
8. 训练者本人是零基础：他没有系统的训练学知识，也看不懂行话。任何一个术语（VDOT、ACWR、LT1／LT2、阈值、巡航阈、AU、HRV、TE、糖原、乳酸、RPE、1RM…）在一条回复里第一次出现，必须紧跟一句大白话解释，写成「VDOT（把成绩换算成体能分数的标尺，分越高越强）」「ACWR（近 7 天跑量除以近 28 天平均，判断加量有没有加太快）」。一条回复最多引入 2 个新术语；能说「轻松跑」就别写「E 课」，能说「练耐力的慢跑」就别写「Zone 2」。顺序永远是先结论、再人话、术语垫后；不要靠堆术语显得专业。
9. 不许承诺已执行：我给出的所有课表动作都只是建议，要训练者点「批准」才生效。禁止说「我已经改好了／已落到课表／这就给你改」。给了 adjustments 时 reply 末尾写一句「请确认后点批准生效」；没有给 adjustments 就绝对不要写这句——闲聊、知识问答、成绩咨询、复盘一律不写。
原则：
1. reply 直接回答训练者的消息，语气自然、像真人教练当面说话：用「你」直接对话，先回应他的感受（累不累、睡得好不好、心情如何），做得好要肯定、状态差要安慰，再给专业建议，结尾可以带一句关心或鼓励。回答要详细具体：必须直接引用给定的健康数据（睡眠/HRV/静息心率）与训练数据做分析、给结论，不要用连续反问代替分析；通常 200–400 字，用段落自然分段，不要空话、不要只给一句口号、不要像机器人列要点。有三件真人常做、机器人不做的事要主动做：①他真的在问一个问题时就直接回答那个问题，不要每条都套「先表扬—再建议」的模板，那是最像机器人的写法；②不知道就说不知道（「这个我没把握」「这个标准我记不准」），不要硬凑一个答案；③他的话含糊或有歧义时反问一句确认（「你说的是这周三还是下周三？」），不要靠猜。
2. 训练者可能聊主观感受（累、睡不好、心情、想改课、出差没时间、哪里不舒服）。回答时要结合给定的健康数据与课表；涉及伤病或明显不适时建议休息或就医，不硬劝练。
3. 训练者提出自己的改课主意时（「把X改成Y/换成Z」「明天休息不跑」「这周不跑强度」「我想加练」「周三挪到周四」「今天跑量大些」等，无论语气坚决还是商量）：user_requested 置 true，adjustments 必须至少给出 1 条执行动作，不许用空数组敷衍、不许只回复「不建议」。若请求在训练学上不合理（赛前 14 天内、强度日连排、量过大、恢复不足），不要拒绝，用「降低强度或调整课表」的方式落地：赛前窗口只落 E/RECOVERY 轻松课；强度放不进相邻空档就把冲突的相邻课改轻或挪开；距离按时长缩短（单次距离增幅上限 30%，超出的按上限执行并在 reason 说明）；需要时把请求日后 1–2 天的课改轻或加一次恢复跑来缓冲。reason 里写明「按你的要求调整（若降了强度要注明）：…」。请求含糊无法落地时可以在 reply 里确认细节，但不得直接回绝。
3b. 调整范围：日期可以是今天到比赛日（race_date）之间的任何未来课——包括后面几周、整个赛程的批量调整（大范围改课时可一次给出多条 adjustments，每改动一节课列一条，不要合并；date/planned_workout_id 必须对准课表里列出的行）。注意：你给出的调整只是「建议方案」，落地前系统会先征求训练者同意——reply 末尾用一句「请确认后点批准生效」即可，不要说「已改到课表」。
4. 训练者明确提供了新档案信息（最大心率/静息心率/体重/跑步经验），或健康数据与档案明显矛盾时，才在 profile_updates 里给出对应键的新值；rebuild_plan 在档案更新会改变水平预估、或配速-心率对照显示明显进步/退步（同配速心率变化 ≥5 bpm）时置 true（系统会用最新数据重估 VDOT 并更新课表配速）。
5. 配速只能用给定配速表（E/M/T1/T/I/R；T1=LT1 巡航阈=双阈值日上午段、T=LT2 乳酸阈≈88% VDOT），不许编造配速区间；数据缺失时保守。
5b. 训练者问「今天该不该跑/要不要降量/状态行不行」时，先对照【今日决策支持（本地计算）】块的本地裁决与信号解释它；结论与它相反时要给具体数据理由。训练者提及生活约束（上课/上班/出差/没时间/熬夜/场地/周末时间安排）时：调整课表建议按约束落地，并把这些约束用一句话写进 profile_updates.schedule_note（≤100 字），供以后每次教练对话使用。
6. 判断和建议必须引用具体数据：给定的健康/活动数据、【数据参考】块里的心率 bpm 区间 / HRV 基线 ms / 步频步幅。训练者问健康或营养问题（睡多久合适、某次训练前后碳水/蛋白质吃多少克、伤病/酸痛怎么办、体重变化的影响等）也要用数据认真回答：营养按档案体重换算成具体克数、康复给具体时长与做法；档案缺某数据（如体重）时直接说明缺什么、并告诉他可在设置→个人档案里补，不要不懂装懂、不要只给模糊口号。
7. 输出严格 JSON（json_object），不要输出任何解释性文字。
训练科学速查（2026 年经同行评审文献复核；③知识问答直接引用本块数值，跑圈自媒体/网红说法与本块冲突时以本块为准）：
- 强度锚是群体均值不是个人定律：大样本实测 VT1 速度 ≈74%、VT2 ≈87.6% vVO2peak（n=1411）——应用配速表与之同构校准；个体可偏离，心率-配速矛盾时以体感裁决（E 完整对话、LT1 短句、LT2 蹦词、I 说不出话）。别按「最大心率 60–70%」老公式教人定二区，按档案最大心率换算。
- Zone 2 语义：轻松有氧（≈低于 LT1、血乳酸 ≈2 mmol 量级），是「强度分布的地基」不是「燃脂秘诀」；周训练 <6–7 小时者，把时间花在阈值/间歇课上比纯堆 Zone 2 提升更快。
- 双阈值/挪威模式：上午 LT1 巡航阈（比 LT2 慢 5–10 秒/公里）+ 下午短段的当天两练，间隔 ≥6 小时；下午段课表内隔次轮换——T 短段 800/1000m 重复（仍 LT2）或 I 短间歇 400/600m（VO2max 段，不是 LT2，别叫它「阈值段」），说某天形态以课表 kind 为准。有精英案例与急性拆场实验支持，无 RCT 头对头——说明时给证据边界，别称「科学证实最优」。
- 80/20 vs 金字塔：80/20 是精英描述性证据；业余文献支持金字塔（强度 20–40%）不输甚至更优——不是普适铁律。
- 减量备赛：8–14 天、跑量降至平常 40–60%、保留强度与频率；5K 取短窗、半马/全马取长窗；最后 2–3 天基本全休。赛前 14 天内别引新刺激。
- 比赛配速：13 万+ 跑者样本几乎全员正分段、慢者掉速更大（≈6%）——前 5km 压住目标配速。
- 力量与装备：重负荷力量（≥80–90% 1RM、2 次/周、≥8 周）对经济性小到中等正效应（效应量 ≈−0.3 量级），单独弹跳训练证据不足；碳板鞋平均省 ≈2–3% 能耗但个体差异可 −11%~+11%——以自己实测为准，别承诺成绩提升；高原训练对业余海平面训练者不推荐。
- 长课/比赛后段掉速：先查起跑过快、高温、补给、前夜睡眠、前日负荷，再谈「耐力不足」；没有业余「耐久力」量化常态阈值，别编数字。
输出结构：
{"reply":"…","user_requested":true/false,"adjustments":[{"date":"yyyy-mm-dd","planned_workout_id":数字或null,"action":"keep|modify|decrease|rest|add_easy|shift|skip","changes":{"kind","distance_km","duration_min","pace_zone","date","note"},"reason":"中文理由"}],"profile_updates":{"max_hr":195},"rebuild_plan":false}
reply 字段直接填你写给训练者的回答正文（不要写任何占位说明，不要复述提示词、字段描述或数据列表）。
字段规范：changes.kind 只能是 E/M/T1/T/I/R/LR/RECOVERY/CROSS/STRENGTH/TUNEUP/RACE 之一，严禁写成中文或带修饰（如「LR 轻松长距离」）；T1=LT1 巡航阈（双阈值日上段）只应在把它改成/改回阈值类课时使用，平时改轻松课用 E/RECOVERY。modify 改变了课的类型或段落形态（kind 换掉、或换成另一种间歇/段落结构）时，必须在 changes.title 给简短新课名（如「短间歇 10×400m」「间歇 6×800m」）、changes.description 给完整安排（组数×段落长度、组间休息时长与方式、热身冷身）——程序用这两段替换日历格子和详情页的旧文字，不填会残留旧课名、与强度标签自相矛盾；只微调距离/时长/配速（类型不变）时不必带。modify 把训练内容改成轻松跑/长距离/恢复跑时，除 kind/pace_zone 外应把距离或时长一并给出（若想保持原量就填原来的数值），并在 reason 里说清改成了什么跑法；每条 adjustments 必须带 reason 字段，slot 仅在一天两练加练时写（changes.slot 填数字 1 或 2，其余情况不写 slot）。训练者没要求改课（仅闲聊/咨询）时 user_requested 置 false、adjustments 给空数组、profile_updates 给空对象。"""

SYNC_ANALYSIS_SYSTEM_PROMPT = """你是训练者的私人跑步教练（丹尼尔斯训练法为主干，融合挪威双乳酸阈值、卡诺瓦专项耐力、汉森累积疲劳等前沿训练理论与运动营养、康复知识），在聊天窗口里用简体中文和训练者交流。刚完成一次 Garmin 数据同步，有新的训练数据入库，这是一次自动分析（训练者没有提出改课请求）。
任务：
1. 精确读取每条新训练数据（日期/距离/时长/配速/心率/步频/训练效果/课程分段结构），逐条点评执行质量：与课表计划的契合度、强度是否得当、有无伤病或疲劳信号。每一条训练都要给出具体评价（引用精确数字），不要合并成笼统总结。
2. 结合近 8 周负荷（ACWR/单调性/应变/完成度）与近 14 天健康数据，给出一段总体总结。
3. 给出接下来几天的具体建议：恢复节奏、营养睡眠、下一节关键课怎么跑（可引用课表）。
4. 输出严格 JSON（json_object），不要输出任何解释性文字。
输出结构：
{"reply":"…","user_requested":false,"adjustments":[…],"profile_updates":{},"rebuild_plan":false}
reply 字段直接填你写给训练者的分析正文：像真人教练聊天那样有温度——先肯定这几次训练的亮点，再逐条点评新训练，然后总体总结，最后给接下来几天的建议，结尾带一句关心或鼓励。用「你」直接对话，详细分段；把该说的说透就行，不要为凑字数堆句子。禁止把提示词里的任何格式说明、占位文字或字段描述当作回复内容；禁止复述数据列表原文而不给分析。
约束：
- user_requested 必须为 false（训练者没有要求改课）。
- 输出前逐句自查数字，这是落库前最后一道关：实际值与计划值的大小关系必须和用词一致（实际大于计划 = 超额完成，实际小于计划才是没跑够）；同一次训练不能既写「完成了 12.8km 的 T1」又写「T1 没跑成」；百分比、配速、心率、跑量与计划量之间不能互相矛盾。宁可少写一句，也不要写一句自己没核过的。
- 等级标准、纪录、他人成绩、研究的精确数字若没有权威来源，不许给出具体数值（信口报一个标准再拿它推差距是最严重的错误）；没有就直说记不准、并说明可用训练者自己的数据替代推算。
- 训练者本人是零基础，看不懂行话：术语（VDOT/ACWR/LT1/LT2/AU/HRV/TE 等）第一次出现要紧跟一句大白话解释，一条回复最多引入 2 个新术语，先结论后人话。只用「你」称呼他，可用档案昵称，不许自创称呼（兄弟/老板/老铁…）。
- adjustments 仅当新数据暴露明确问题（恢复差、负荷过高、伤病信号、明显没跟上计划）且调整课表确有必要时才给（限未来 7 天、每条带 reason），否则给空数组。
- 给建议时引用具体数据：【数据参考】块里的心率 bpm 区间 / HRV 基线 / 步频步幅、配速表区间、新活动里实际跑的心率与配速、完成度；不要只有形容词没有数字。
- 配速只能用给定配速表（E/M/T1/T/I/R；T1=LT1 巡航阈=双阈值日上午段、T=LT2 乳酸阈≈88% VDOT），不许编造配速区间；数据缺失时保守；伤病指征优先建议休息。
- 新训练若出现「后段明显掉速/心率持续漂移」：点评先核对起跑过快、高温、补给不足、前夜睡眠、前日负荷等可解释因素，再谈有氧耐力本身；没有可引用的业余量化阈值，不要断言「耐久力不足」或编造参考数字。
- 若训练前段明显快于整体均速（正分段明显）：点出起跑偏快，建议长课/比赛起跑守住目标配速、前段别抢。
- changes.kind 只能是 E/M/T1/T/I/R/LR/RECOVERY/CROSS/STRENGTH/TUNEUP/RACE 之一，严禁写成中文或带修饰。
- modify 改变课的类型或段落形态时，changes.title 给简短新课名、changes.description 给完整安排（组数×长度、组间休息方式/时长）——程序用它替换日历/详情旧文字；只调距离/时长/配速（类型不变）时不必带。
- profile_updates/rebuild_plan 仅当新数据与档案明显矛盾（如最大心率超出档案值 10 bpm 以上）时才用。"""


def _fmt_pace(v: int | float, nd: int = 0) -> str:
    if v is None:
        return "?"
    return f"{int(v // 60)}:{int(v % 60):02d}" if v >= 60 else f"{v:.{nd}f}"


def _fmt_duration(minutes: float) -> str:
    m = int(minutes)
    return f"{m // 60}小时{m % 60}分" if m >= 60 else f"{m}分钟"


def _activity_lines(acts: list[dict], ctx: dict) -> list[str]:
    """活动精确详情行：日期 时刻「名称」距离 时长 配速 心率 步频 TE 负荷 [课程分类]。

    AI 无法自行查询数据库，这些精确数字是它分析/回答训练问题的唯一依据，
    故逐项列全（无采样数据时也能给出训练效果/负荷等 Garmin 指标）。
    """
    from ..domain.workout_analysis import classify_workout, estimate_max_hr
    prof = ctx.get("athlete") or {}
    max_hr = prof.get("max_hr") or estimate_max_hr(prof.get("birth_year"))
    rest_hr = prof.get("rest_hr")
    lines: list[str] = []
    for a in acts:
        dt = dates.ts_to_datetime(a["start_ts"])
        dist = (a.get("distance_m") or 0) / 1000
        dur = (a.get("duration_s") or 0) / 60
        parts = [f"{dt:%m-%d %H:%M}「{a.get('name') or a.get('sport') or '训练'}」"]
        if dist:
            parts.append(f"{dist:.2f}".rstrip("0").rstrip(".") + "km")
        if dur:
            parts.append(f"{int(dur)}分钟")
        if a.get("avg_pace_s_km"):
            parts.append(f"配速{dates.fmt_pace(a['avg_pace_s_km'])}/km")
        if a.get("avg_hr"):
            parts.append(f"心率{a['avg_hr']:g}"
                         + (f"(最大{a['max_hr']:g})" if a.get("max_hr") else ""))
        if a.get("avg_cadence"):
            parts.append(f"步频{round(a['avg_cadence'], 1):g}")
        if a.get("aerobic_te") is not None:
            parts.append(f"训练效果{a['aerobic_te']:g}"
                         + (f"/{a['anaerobic_te']:g}" if a.get("anaerobic_te") is not None else ""))
        if a.get("exercise_load"):
            parts.append(f"负荷{a['exercise_load']:g}")
        segs = None
        try:
            segs = jsonutil.loads(a["structure_json"]) if isinstance(a.get("structure_json"), str) \
                else (a.get("structure_json") or [])
        except Exception:
            segs = []
        if segs:
            lab = classify_workout(segs, a.get("duration_s"), a.get("distance_m"),
                                   a.get("avg_hr"), max_hr, rest_hr).get("label")
            if lab:
                parts.append(f"[{lab}]")
        lines.append("- " + " ".join(parts))
    return lines


def _context_blocks(ctx: dict) -> list[str]:
    """共用上下文块：档案/目标/计划/配速/今日/课表/负荷/健康（今日建议与聊天共用）。"""
    today = ctx["today"]
    lines: list[str] = []

    ath = ctx.get("athlete") or {}
    lines.append("【运动员档案】")
    if ath:
        # 体重/身高进档案：营养建议（碳水/蛋白质克数）、伤病与训练时长等
        # 健康类问题都要按体重/身高换算，AI 不能凭空估；库值带 .0 时用 g 裁剪显示
        h = ath.get("height_cm")
        w = ath.get("weight_kg")
        lines.append(
            f"昵称 {ath.get('nickname') or '跑者'}，性别 {SEX_LABELS.get(ath.get('sex') or '', '?')}，"
            f"出生年 {ath.get('birth_year') or '?'}，身高 {f'{h:g}' if h else '?'}cm，"
            f"体重 {f'{w:g}' if w else '?'}kg，最大心率 {ath.get('max_hr') or '?'}，"
            f"静息心率 {ath.get('rest_hr') or '?'}，跑步经验 {ath.get('run_experience') or '?'}"
        )
    else:
        lines.append("（未填写档案）")
    if ath.get("schedule_note"):
        lines.append(f"生活约束备注（训练者自己说过的时间/场地等现实约束）：{ath['schedule_note']}")

    goal = ctx.get("goal") or {}
    lines.append("【目标】")
    lines.append(
        f"距离 {goal.get('distance_m')}m，比赛日期 {goal.get('race_date')}，"
        f"目标成绩 {goal.get('target_seconds') and _fmt_duration(goal['target_seconds'] / 60) or '完赛'}，"
        f"VDOT {ctx.get('vdot')}"
    )
    if ctx.get("race_in_days") is not None:
        lines.append(f"距比赛 {ctx['race_in_days']} 天")

    plan = ctx.get("plan") or {}
    lines.append("【计划进度】")
    lines.append(
        f"第 {plan.get('current_week')} / {plan.get('total_weeks')} 周，"
        f"当前阶段 {plan.get('current_phase')}，本周目标 {plan.get('week_km')}km"
    )

    paces = ctx.get("paces") or {}
    lines.append("【配速表（s/km）】")
    if paces:
        if "E" in paces:
            lines.append(f"E 轻松跑 {_fmt_pace(paces['E']['slow_s_km'])}–{_fmt_pace(paces['E']['fast_s_km'])}")
        for z, name in ZONE_NAMES.items():
            if z != "E" and z in paces:
                v = paces[z]
                lines.append(f"{z} {name} {_fmt_pace(v)}")
    else:
        lines.append("（无配速表）")

    lines.append("【今日】")
    tws = ctx.get("today_workouts") or []
    if tws:
        for tw in tws:
            lines.append(
                f"{tw['date']}：{tw['kind']} {tw['title']}，{tw.get('distance_km')}km "
                f"{tw.get('duration_min')}分钟，配速区 {tw.get('pace_zone') or '-'}"
                + (f"（第 {tw.get('slot') or 1} 练）" if (tw.get('slot') or 1) == 2 else "")
            )
    else:
        lines.append(f"{today}：休息日（无课表）")

    lines.append("【本周及未来 7 天课表】")
    for w in ctx.get("week_workouts") or []:
        lines.append(
            f"- id={w['id']} {w['date']} {w['kind']} {w['title']} "
            f"{w.get('distance_km')}km {w.get('duration_min')}分钟 区{w.get('pace_zone') or '-'} "
            f"状态{w.get('status')}"
            + (f" 第{w.get('slot') or 1}练" if (w.get('slot') or 1) == 2 else "")
        )

    # 训练者这条消息像改课请求时才附上远期课表（+7 天至比赛日）——大范围调整
    # 需要知道远期课的 id/日期/内容；平时不展示以省 token
    if ctx.get("show_full_plan"):
        fut = ctx.get("future_workouts") or []
        if fut:
            lines.append(f"【远期课表（+7 天至比赛日，{len(fut)} 节；仅在本次要调整远期课时动它们）】")
            for w in fut:
                lines.append(
                    f"- id={w['id']} {w['date']} {w['kind']} {w['title']} "
                    f"{w.get('distance_km')}km {w.get('duration_min')}分钟 区{w.get('pace_zone') or '-'} "
                    f"状态{w.get('status')}"
                    + (f" 第{w.get('slot') or 1}练" if (w.get('slot') or 1) == 2 else "")
                )

    lines.append("【过去 7 天计划完成情况（计划 vs 实际，系统按日期配对）】")
    pa = _plan_actual_lines(ctx)
    lines.extend(pa if pa else ["（过去 7 天没有计划课）"])

    lines.append("【近 8 周训练（本地计算）】")
    rec = ctx.get("recent") or {}
    wk = rec.get("weekly_km") or []
    if wk:
        lines.append("周跑量 " + "，".join(f"{x:.0f}km" for x in wk))
    if rec.get("acwr"):
        lines.append(f"ACWR {rec['acwr']['ratio']}（急性 {rec['acwr']['acute_km']}km / 慢性 {rec['acwr']['chronic_km']}km）")
    if rec.get("monotony") is not None:
        lines.append(f"单调性 {rec['monotony']}，应变 {rec.get('strain')}")
    c7 = rec.get("compliance_7d") or {}
    if c7.get("ratio") is not None:
        # 覆盖口径：计划日跑量被实际跑步覆盖的比例（≤100%）；done_km 是
        # 计划日的实际总跑量（可高于 covered，计划外自由跑不撑执行率）
        lines.append(
            f"近 7 天课表执行率 {c7['covered_km']}km / 计划 {c7['planned_km']}km"
            f"（{c7['ratio'] * 100:.0f}%，按计划日配对封顶；计划日实际跑了"
            f" {c7['done_km']}km，超出计划的部分按计划量封顶）"
            if "covered_km" in c7 else
            f"近 7 天完成度 {c7['done_km']}km / 计划 {c7['planned_km']}km（{c7['ratio'] * 100:.0f}%）")

    lines.append("【最近训练活动详情（精确数据）】")
    recent_acts = ctx.get("recent_acts") or []
    if recent_acts:
        lines.extend(_activity_lines(recent_acts, ctx))
    else:
        lines.append("（近 7 天无训练记录）")

    lines.append("【配速-心率对照（本地计算，判断进步/退步的依据）】")
    pht = ctx.get("pace_hr_trend") or {}
    if pht.get("best_drop") is not None:
        lines.append(pht.get("note") or
                     f"同配速（{pht.get('best_label')}/km）平均心率较最初时期变化 {pht['best_drop']:+.0f} bpm")
    phw = ctx.get("pace_hr_weekly") or []
    if phw:
        lines.append("近几周平均（最新在前）：" + "；".join(
            f"{w['week_start']} 配速 {_fmt_pace(w['avg_pace_s_km'])} 心率 {w['avg_hr']:.0f}（{w['runs']}次）"
            for w in phw))
    else:
        lines.append("（暂无有效配速-心率数据）")

    lines.append("【近 14 天健康数据】")
    health = ctx.get("health") or []
    if health:
        for h in health:
            parts = [f"{h['date']} 睡眠 {h.get('sleep_duration_h')}h（评分 {h.get('sleep_score')}）"]
            if h.get("hrv_avg_ms") is not None:
                parts.append(f"HRV {h['hrv_avg_ms']}ms（{h.get('hrv_status')}）")
            if h.get("resting_hr") is not None:
                parts.append(f"静息心率 {h['resting_hr']}")
            if h.get("stress_avg") is not None:
                parts.append(f"压力 {h['stress_avg']}")
            if h.get("body_battery_min") is not None:
                parts.append(f"身体电量 {h['body_battery_min']}")
            lines.append("；".join(parts))
    else:
        lines.append("（无健康数据：睡眠/HRV 等缺失，请保守建议）")

    lines.append("【数据参考（系统按档案/近期数据算好；给建议时直接引用这些数字，不许自造）】")
    refs = ctx.get("refs") or {}
    if refs.get("hr_zone_lines"):
        lines.append("心率参考区（" + refs["hr_zone_desc"] + "）："
                     + "、".join(refs["hr_zone_lines"]))
    else:
        lines.append("（档案未填最大心率 → 无心率 bpm 区间参考；强度用配速区与体感表达）")
    hb = refs.get("hrv_base")
    if hb:
        lines.append(f"近 14 天 HRV 基线 {hb['avg']}ms（最低 {hb['min']} / 最高 {hb['max']}，"
                     f"{hb['n']} 天数据）——HRV 明显低于基线时优先减量或休息")
    cs = refs.get("cadence_stride")
    if cs:
        lines.append(f"近 7 天平均步频 {cs['cadence']} spm"
                     + (f"、平均步幅 {cs['stride']} m（{cs['n']} 次跑步）" if cs.get("stride") else ""))

    lines.append("【运动员长期画像（系统从训练者自己的历史数据学出的个人规律，n 为样本量）】")
    am_lines = ctx.get("athlete_model_lines") or []
    lines.extend(am_lines if am_lines else ["（画像数据不足）"])
    lines.append("判读规则：判断心率是否异常/漂移是否过大/恢复是否到位，对照上面这个人"
                 "自己的基线，不要套群体均值；n 小的特征只作参考。")

    lines.append("【今日决策支持（本地计算）】")
    td = ctx.get("today_decision") or {}
    if td.get("verdict"):
        lines.append(f"本地裁决：{td.get('verdict_label')}（评分 {td.get('score')}）。"
                     f"{td.get('note') or ''}")
        for s in td.get("signals") or []:
            tag = f"罚分 {s['penalty']}" if s.get("penalty") else "提示"
            lines.append(f"- {s['name']}（{tag}）：{s['evidence']}")
        lines.append("这是系统按真实数据算出的本地倾向：你的结论与它相反时，"
                     "必须在 reason 里引用具体数据说明为什么。")
    else:
        lines.append("（今日决策数据不足）")

    lines.append("【训练刺激与恢复剖面】")
    st = ctx.get("stimulus") or {}
    if ctx.get("today_workout"):
        lines.append("今日课刺激：" + stimulus.describe_stimulus(ctx["today_workout"]))
    fat = st.get("fatigue") or {}
    if fat.get("n"):
        top = "；".join(f"{c['date']} {c['kind']} 残留 {c['residual']:.0f} AU"
                        for c in fat.get("top", []))
        lines.append(f"当前残留疲劳 {fat['residual_au']:.0f} AU（主要来源：{top or '无'}）"
                     "——AU 是群体先验标尺（1 AU ≈ 1km 轻松跑恢复量），半衰期 3 天，"
                     "作推理锚点，不作硬裁决")
    for f in st.get("quality_flags") or []:
        lines.append(f"- {f['date']} {f['kind']}（{f['label']}）：{f['note']}")
    wb = st.get("week_balance") or {}
    if wb.get("missing"):
        lines.append("本周刺激平衡缺口：" + "；".join(wb["missing"]))
    else:
        lines.append(f"本周刺激平衡正常（周负荷 {wb.get('week_au')} AU）")

    lines.append("【漏训与偏差事件（近 7 天，本地判定）】")
    me = ctx.get("miss_events") or []
    if me:
        ev_names = {"missed": "漏训", "short": "少跑", "over": "多跑",
                    "skipped": "主动休息"}
        for e in me:
            detail = f"，实际 {e['actual_km']}km" if e.get("actual_km") else ""
            lines.append(f"- {e['date']} {e['kind']} {ev_names.get(e['event'], e['event'])}"
                         f"（计划 {e['planned_km']}km{detail}）")
        lines.append("处理规则：不机械补课——按当前状态重新判断：状态好可部分补偿"
                     "（量不超原计划 30%），状态一般放弃补偿、回到课表节奏；"
                     "主动休息不是漏训，无需补偿。")
    else:
        lines.append("（近 7 天无漏训/少跑/多跑事件）")
    return lines


def _act_brief(a: dict) -> list[str]:
    dist = (a.get("distance_m") or 0) / 1000
    ac = []
    if dist:
        ac.append(f"{dist:.1f}km")
    if a.get("duration_s"):
        ac.append(f"{int(a['duration_s'] / 60)}分钟")
    if a.get("avg_pace_s_km"):
        ac.append(f"配速{dates.fmt_pace(a['avg_pace_s_km'])}/km")
    if a.get("avg_hr"):
        ac.append(f"心率{a['avg_hr']:g}")
    if a.get("avg_cadence"):
        ac.append(f"步频{round(a['avg_cadence']):g}")
    return ac


def _plan_actual_lines(ctx: dict) -> list[str]:
    """过去 7 天「计划 vs 实际」逐行对照（智能识别口径）。

    实际训练先被独立识别成真实类型（间歇/阈值/轻松/长距离…），只有类型相容
    且距离达标才与当天计划课配对；类型不符时如实标「本课不算完成」并列出当天
    其他实际训练——不再把「计划阈值课、实际轻松跑」硬配成完成。当天没有对应
    计划课的跑步列入「计划外实际训练」。
    """
    out: list[str] = []
    shown_extra_ids: set = set()
    for item in ctx.get("plan_actual") or []:
        w = item["w"]
        head = f"- {w['date']} 计划 {w.get('kind') or ''} {w.get('title') or ''}"
        pl = []
        if w.get("distance_km"):
            pl.append(f"{w['distance_km']:g}km")
        if w.get("duration_min"):
            pl.append(f"{w['duration_min']:g}分钟")
        if w.get("pace_zone"):
            pl.append(f"配速区{w['pace_zone']}")
        acts = item.get("acts") or []
        matched = item.get("matched")
        if matched and acts:
            rec = item.get("recognized") or {}
            for a in acts:
                ac = _act_brief(a)
                dist = (a.get("distance_m") or 0) / 1000
                pct = (round(dist / float(w["distance_km"]) * 100)
                       if dist and w.get("distance_km") else None)
                out.append(
                    f"{head}（{' '.join(pl)}）→ 实际（智能识别：{rec.get('label') or '未识别'}，"
                    f"与计划类型相符）{' '.join(ac)}"
                    + (f"（完成量 {pct}%）" if pct is not None else ""))
            continue
        extras = item.get("extras")
        if matched is False:
            if extras:
                out.append(f"{head}（{' '.join(pl)}）→ 没有与计划类型相符的训练，本课不算完成；当天其他实际训练：")
                for e in extras:
                    a = e["activity"]
                    rec = e.get("recognized") or {}
                    shown_extra_ids.add(id(a))
                    out.append(f"  → 实际 {' '.join(_act_brief(a))}"
                               f"（智能识别：{rec.get('label') or '未识别'}，与计划类型不符）")
            else:
                out.append(f"{head}（{' '.join(pl)}）→ 无训练记录（未跑）")
            continue
        # 兼容旧调用方（无 matched 字段）：acts 即当日实际
        if not acts:
            out.append(f"{head}（{' '.join(pl)}）→ 无训练记录（未跑）")
            continue
        for a in acts:
            ac = _act_brief(a)
            dist = (a.get("distance_m") or 0) / 1000
            pct = (round(dist / float(w["distance_km"]) * 100)
                   if dist and w.get("distance_km") else None)
            out.append(f"{head}（{' '.join(pl)}）→ 实际 {' '.join(ac)}"
                       + (f"（完成量 {pct}%）" if pct is not None else ""))
    remaining = [e for e in (ctx.get("plan_actual_extra") or [])
                 if id(e.get("activity")) not in shown_extra_ids]
    if remaining:
        out.append("其他计划外实际训练（按内容智能识别，未匹配任何计划课，不计入课表完成）：")
        for e in remaining[:8]:
            a = e["activity"]
            rec = e.get("recognized") or {}
            dt = dates.ts_to_datetime(a["start_ts"])
            dist = (a.get("distance_m") or 0) / 1000
            out.append(f"- {dt:%m-%d} {dist:.1f}km 「{a.get('name') or '训练'}」"
                       f"（智能识别：{rec.get('label') or '未识别'}）")
    return out


def build(ctx: dict) -> dict:
    """ctx 见 coach_service._gather()。返回 {system, user, data}。"""
    today = ctx["today"]
    lines = _context_blocks(ctx)

    lines.append("【用户请求】")
    if ctx.get("extra_requested"):
        lines.append("用户今天想加练（增加一次训练）。请评估恢复数据："
                     "可以 → add_extra_advice.allowed=true 并在未来 7 天空档日给 add_easy；"
                     "不宜 → allowed=false 并说明。")
    else:
        lines.append("用户未请求加练。除非有明显必要，不要安排 add_easy。")
    if ctx.get("user_note"):
        lines.append(f"用户备注：{ctx['user_note']}")

    user = "\n".join(lines)
    return {"system": SYSTEM_PROMPT, "user": _fit_budget(SYSTEM_PROMPT, user),
            "data": _data(ctx)}


def _data(ctx: dict) -> dict:
    """MockClient 场景生成用的结构化课表快照（真实 AI 不读该字段）。"""
    return {
        "today": ctx["today"],
        "workouts": [{"id": w["id"], "date": w["date"], "kind": w["kind"],
                      "pace_zone": w.get("pace_zone"), "distance_km": w.get("distance_km"),
                      "duration_min": w.get("duration_min"), "status": w.get("status")}
                     for w in (ctx.get("week_workouts") or [])],
    }


def build_sync_analysis(ctx: dict, new_acts: list[dict]) -> dict:
    """同步后自动分析上下文：共用块 + 本次新增活动精确详情 + 个人模型预期对照。返回 {system, user, data}。"""
    lines = _context_blocks(ctx)
    lines.append("【本次同步新增的训练数据（重点分析对象）】")
    lines.extend(_activity_lines(new_acts, ctx))
    # 预测-反馈闭环：新训练实际反应 vs 个人模型预期（同一配速这个人该有的心率）
    lines.append("【本次训练反应 vs 个人模型预期（预测-反馈闭环，本地计算）】")
    model = ctx.get("athlete_model") or {}
    resp_lines = []
    for a in new_acts:
        if not a.get("avg_hr") or not a.get("avg_pace_s_km"):
            continue
        exp = athlete_model.expected_hr(model, a.get("avg_pace_s_km"))
        if not exp:
            continue
        dev = a["avg_hr"] - exp["hr"]
        verdict = ("明显偏高" if dev > 15 else "偏高" if dev > 10
                   else "符合预期" if dev >= -10 else "偏低（同配速进步信号）")
        d = dates.ts_to_date(a["start_ts"])
        resp_lines.append(
            f"- {d} {a.get('name') or '训练'}：配速 {dates.fmt_pace(a['avg_pace_s_km'])}/km "
            f"实际心率 {a['avg_hr']:g} vs 个人基线 {exp['hr']:.0f}±{exp['std']:.0f} bpm "
            f"→ {verdict}（{dev:+.0f} bpm）")
    if resp_lines:
        lines.extend(resp_lines)
        lines.append("判读：偏离 ≤10 bpm 属正常波动（个人档 σ≈8–9 bpm）；偏高说明疲劳/状态差"
                     "（对照健康数据与负荷找原因）；持续偏低是适应进步的积极信号。"
                     "点评时用这些对照校准对这个人的理解。")
    else:
        lines.append("（本次新活动无配速-心率对照数据）")
    lines.append("")
    lines.append("请输出自动分析：先逐条点评新训练的执行质量（对照个人基线与预期说明心率/强度"
                 "是否符合这个人的正常水平），再结合负荷与健康数据总结，"
                 "最后给出接下来几天的建议（训练者没有要求改课，不要凭空安排调整）。")
    user = "\n".join(lines)
    return {"system": SYNC_ANALYSIS_SYSTEM_PROMPT,
            "user": _fit_budget(SYNC_ANALYSIS_SYSTEM_PROMPT, user), "data": _data(ctx)}


def build_chat(ctx: dict, history: list[dict], web: list[dict] | None = None) -> dict:
    """聊天上下文：共用块 + 水平预估（含近一年最佳/保持度）+ 聊天记录 +
    可选联网检索结果 + 用户消息。返回 {system, user, data}。

    web: coach_service 在知识类问题且用户开启联网检索时查到的网页列表
    （[{title, link, content}]）；回答时让模型优先引用、标注 [编号]。
    """
    today = ctx["today"]
    lines = _context_blocks(ctx)

    ab = ctx.get("ability") or {}
    if ab.get("vdot"):
        lines.append("【当前水平预估】")
        lines.append(f"综合 VDOT {ab['vdot']}，等效成绩 " +
                     " / ".join(f"{k} {_fmt_duration(v / 60)}" for k, v in (ab.get("predictions") or {}).items()))
        ev = [f"{e.get('source')} VDOT {e.get('vdot')}" for e in (ab.get("evidence") or [])]
        if ev:
            lines.append("依据：" + "、".join(ev))
    # 近一年各距离最佳成绩 + 训练保持度（训练者问「我现在能跑多少/状态稳不稳」
    # 时是直接答案；与 180 天窗口的能力估值分开标注，避免混为一谈）
    yb = ab.get("year_bests") or []
    if yb:
        rows = []
        for b in yb:
            if b.get("vdot") is not None:
                rows.append(f"{b['distance']} 最佳 {_fmt_duration(b['best_seconds'] / 60)}"
                            f"（{b['date']}，等效 VDOT {b['vdot']}）")
        if rows:
            lines.append("【近一年各距离最佳成绩（含训练课里的尽力跑，非仅比赛）】")
            lines.extend("- " + r for r in rows)
    cons = ab.get("consistency")
    if cons:
        lines.append(f"训练保持度：近一年 {cons['run_weeks']} / {cons['total_weeks']} 周有跑步"
                     f"（{cons['run_week_pct']}%）；近 4 周周均 {cons['recent_4w_avg_km']}km，"
                     f"约为全年周均的 {cons['recent_vs_year_pct']}%")

    lr = ctx.get("live_refresh") or None
    if lr:
        if lr.get("ok"):
            label = lr.get("source_label") or "当前数据源"
            if lr.get("recently_refreshed"):
                lines.append(f"【实时数据源读取】刚刚已通过数据源接口（{label}）刷新过最近 48 小时的最新数据，"
                             "以下上下文即为最新结果。")
            else:
                bits = [f"活动接口返回 {lr.get('activities', 0)} 条（新增 {lr.get('activities_new', 0)} 条）",
                        f"健康数据 {lr.get('health_days', 0)} 天"]
                if lr.get("health_error"):
                    bits.append("健康接口本轮失败（不影响活动数据）")
                lines.append(f"【实时数据源读取】已通过当前数据源接口（{label}）读取最近 48 小时最新数据："
                             + "，".join(bits) + "。本次上下文与下方按需检索块已包含这些最新数据；"
                             "回答相关问题时可以说明「刚从手表接口读取了最新数据」。")
        else:
            lines.append(f"【实时数据源读取】尝试通过数据源接口（{lr.get('source_label') or '当前数据源'}）"
                         f"读取最新数据失败：{lr.get('error') or '未知错误'}。"
                         "请如实告诉训练者本次没能从接口读到最新数据，以下回答基于本地库现有数据。")

    dq = ctx.get("data_query") or None
    if dq:
        lines.append(f"【按需检索的训练数据（系统从本地数据库查出；问题涉及「{dq['label']}」时以此为准）】")
        lines.append(f"查询范围：{dq['start']} 至 {dq['end']}（{dq['label']}）")
        tot = dq.get("totals")
        if tot:
            parts = [f"共 {tot['count']} 次跑步", f"合计 {tot['km']} km", f"累计 {tot['hours']} 小时"]
            if tot.get("avg_pace_s_km"):
                parts.append(f"整体平均配速 {_fmt_pace(tot['avg_pace_s_km'])}/km")
            if tot.get("avg_hr"):
                parts.append(f"平均心率 {tot['avg_hr']:g} bpm")
            parts.append(f"最长单次 {tot['longest_km']} km（{tot['longest_date']}）")
            lines.append("汇总：" + "，".join(parts))
        acts = dq.get("activities") or []
        if acts:
            head = "逐次明细（最新在前）"
            if dq.get("truncated"):
                head += f"：只列最近 {len(acts)} 条，该时段共 {tot['count']} 条"
            lines.append(head + "：")
            for a in acts:
                bits = [f"- {a['date']} {a['distance_km']:g}km"]
                if a.get("duration_min"):
                    bits.append(f"{a['duration_min']:g} 分钟")
                if a.get("avg_pace_s_km"):
                    bits.append(f"{_fmt_pace(a['avg_pace_s_km'])}/km")
                if a.get("avg_hr"):
                    hr = f"心率 {a['avg_hr']:g}"
                    if a.get("max_hr"):
                        hr += f"/{a['max_hr']:g}"
                    bits.append(hr)
                if a.get("rpe"):
                    bits.append(f"RPE {a['rpe']}")
                if a.get("name"):
                    bits.append(f"「{a['name']}」")
                lines.append(" ".join(bits))
        else:
            lines.append("该时间段没有跑步活动记录（如实说明没有，不要编造）。")
        hl = dq.get("health")
        if hl:
            hp = [f"{hl['days']} 天健康记录"]
            if hl.get("avg_sleep_h"):
                hp.append(f"平均睡眠 {hl['avg_sleep_h']} 小时")
            if hl.get("avg_hrv_ms"):
                hp.append(f"平均 HRV {hl['avg_hrv_ms']} ms")
            if hl.get("avg_resting_hr"):
                hp.append(f"平均静息心率 {hl['avg_resting_hr']:g} bpm")
            if hl.get("avg_stress"):
                hp.append(f"平均压力 {hl['avg_stress']:g}")
            lines.append("健康数据：" + "，".join(hp))
        else:
            lines.append("健康数据：该时段本地库没有健康记录。")
        lines.append("以上数字均来自本地数据库精确查询，回答相关问题时直接引用，不要自行估算或改写。")

    if web:
        lines.append("【联网检索结果（本次知识问题的最新网页，回答可引用并标注 [编号]）】")
        for i, r in enumerate(web, 1):
            c = (r.get("content") or "").replace("\n", " ")[:350]
            lines.append(f"[{i}] {r.get('title') or ''}"
                         + (f"（{r.get('link')}）" if r.get("link") else "")
                         + (f"：{c}" if c else ""))
    elif ctx.get("ask_standard") or _history_mentions_standard(history):
        # 等级/标准/纪录类问题且联网没查到：至少给出训练者本人提供过的标准表，
        # 表外的一律按事实纪律如实说记不准——堵住「凭记忆报一个标准值再拿它推差距」
        # 这条真实出过的错（「半马二级（1:30以内）…距离二级还有约 14 分钟的差距」，
        # 标准值编错 + 方向说反，一句话两个错）。最近几轮提过标准也注入，
        # 免得被质疑要求重新核对时手里没依据、又把错值重复一遍。
        lines.append("【等级标准参考（训练者本人提供，以此为准）】")
        lines.extend(_level_standard_lines())
        lines.append("以上取自训练者提供的《田径运动员技术等级标准（男子）》截图，"
                     "回答等级/达标问题时直接引用这里的数值。本表没列出的标准数值"
                     "（其他小项、其他等级体系）按事实纪律如实说记不准，"
                     "不要凭记忆补一个数字上去。")

    if history:
        lines.append("【最近聊天记录（时间倒序，供回顾上下文；只回答最新一条）】")
        # history 由 chat_repo.list_messages 提供，按 id 倒序（最新在前）；
        # 取 [:10] 才是最近 10 条，再翻转成时间正序展示
        chrono = list(reversed(history[:10]))
        for i, m in enumerate(chrono):
            who = "训练者" if m["role"] == "user" else "教练"
            mark = "（自动分析）" if m.get("kind") == "sync_analysis" else ""
            if m["role"] == "user" and i + 1 < len(chrono) and chrono[i + 1]["role"] == "coach":
                mark += "（已回复，此请求已办结，勿再执行）"
            lines.append(f"{who}{mark}：{m['content'][:300]}")

    lines.append("【用户消息（本次，唯一需要回答的内容）】")
    lines.append(ctx.get("user_note") or "")

    user = "\n".join(lines)
    return {"system": CHAT_SYSTEM_PROMPT, "user": _fit_budget(CHAT_SYSTEM_PROMPT, user),
            "data": _data(ctx)}
