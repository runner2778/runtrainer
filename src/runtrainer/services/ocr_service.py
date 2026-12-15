"""截图识别：调用 Windows 自带 OCR（Windows.Media.Ocr）把成绩截图读成字段。

不引入任何第三方依赖——Windows 10/11 自带 OCR 引擎，通过 PowerShell 的
WinRT 投影调用（脚本内嵌在本模块，运行时落盘，打包后同样可用）。
识别结果是「预填」，最终以用户确认为准：界面必须回显原始识别文本。
"""
from __future__ import annotations

import hashlib
import logging
import re
import subprocess
import unicodedata
from datetime import datetime
from pathlib import Path

from .. import config
from ..domain import activity_edit as ae

log = logging.getLogger(__name__)

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp")
OCR_TIMEOUT_S = 45

# 「认出了成绩」的判据：只有 name 不算（OCR 总能把标题行读出来，若拿它当成功
# 判据，一张风景照配个字也能「识别成功」并预填一个空表单）。
_MEASURE_FIELDS = frozenset({
    "distance_m", "duration_s", "avg_pace_s_km", "avg_hr", "max_hr", "avg_cadence",
    "stride_length_m", "calories", "elevation_gain_m", "feel", "rpe",
})

# PowerShell 5.1 + WinRT 投影（纯 ASCII）。WinRT 的 IAsyncOperation 不能直接
# 等待，用 System.WindowsRuntimeSystemExtensions.AsTask 反射出一个 Await。
_PS_SCRIPT = r"""
param([Parameter(Mandatory=$true)][string]$Path)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime | Out-Null
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($op, $type) {
    $m = $asTaskGeneric.MakeGenericMethod($type)
    $t = $m.Invoke($null, @($op))
    $t.Wait(-1) | Out-Null
    $t.Result
}
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Path)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { [Console]::Error.WriteLine('NO_OCR_ENGINE'); exit 2 }
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
foreach ($line in $result.Lines) { Write-Output $line.Text }
"""

_PUNCT_MAP = {
    "。": ".", "．": ".", "·": ".", "•": ".", "、": ",",
    "：": ":", "；": ";", "，": ",", "！": "!", "？": "?",
    "“": '"', "”": '"', "‘": "'", "’": "'", "′": "'", "″": '"',
    "（": "(", "）": ")", "－": "-", "–": "-", "—": "-", "～": "~",
    "／": "/", "＇": "'", "％": "%",
}

# 「一个数 + 单位」，单位允许 OCR 抖动（公里/千米/km/km/h 都算）
_KM = r"(?:km|KM|Km|公里|千米|㎞)"
_BPM = r"(?:bpm|BPM|次/分|次分|心率)"
_SPM = r"(?:spm|SPM|步/分|步频|步分)"
_KCAL = r"(?:kcal|Kcal|千卡|大卡|卡路里|卡)"
_M = r"(?:m|M|米)"
_MIN = r"(?:分钟|min|MIN|分)"

_TIME_HMS = re.compile(r"\b(\d{1,2}):(\d{2}):(\d{2})\b")
_TIME_MS = re.compile(r"\b(\d{1,3}):(\d{2})\b")
# 配速的分钟/秒分隔符：真机实测 Windows OCR 会把 4'59" 读成 4.59 / 4。59 / 4·59，
# 所以 ' : . " · 都当分隔符。范围守卫（120–900 s/km）会挡掉 10.52 / 1.14 这类小数。
_PACE = re.compile(r"\b(\d{1,2})[:'\".,·](\d{2})\b")
_PACE_LABEL = re.compile(r"/\s*km|每公里|配速|pace", re.IGNORECASE)
_UNIT_ONLY = re.compile(rf"^\s*(?:{_KM}|{_M})\s*$", re.IGNORECASE)
_BARE_NUM = re.compile(r"^\s*(\d{1,3}(?:\.\d{1,3})?)\s*$")

# 各品牌成绩页的字段标签。佳明/Strava/Nike 用英文、COROS/华为/Keep/悦跑圈用中文，
# 同一字段的叫法也不同——「运动时间」是去停表的移动时间，「用时」含停表时间，
# 混用会让配速和负荷都偏大。按标签就近取值，比全局取第一个数字稳。
_MOVING_LABEL = re.compile(r"运动时间|移动时间|有效时间|moving\s*time|active\s*time",
                           re.IGNORECASE)
_ELAPSED_LABEL = re.compile(r"总用时|总时长|用时|耗时|总时间|持续时间|elapsed\s*time|total\s*time",
                            re.IGNORECASE)
_MAX_HR_LABEL = re.compile(r"最大心率|最高心率|max(?:imum)?\s*(?:hr|heart\s*rate)",
                           re.IGNORECASE)
_AVG_HR_LABEL = re.compile(r"平均心率|平均心|avg(?:erage)?\s*(?:hr|heart\s*rate)",
                           re.IGNORECASE)
_CADENCE_LABEL = re.compile(r"平均步频|步频|avg(?:erage)?\s*cadence|cadence",
                            re.IGNORECASE)
_ELEV_LABEL = re.compile(r"累计爬升|爬升|累计上升|elevation\s*gain|(?:total\s*)?ascent",
                         re.IGNORECASE)
_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")

# 日期：佳明/Strava 用 2026-10-20 或 10/20/2026，国内 App 用 2026年10月20日。
# 后面的时间是可选的（有的截图只到日）。年份缺失时按当年猜，跨年再往前推一年。
_DATE_YMD = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?"
                       r"(?:[^\d\n]{0,6}(\d{1,2}):(\d{2}))?")
_DATE_MD = re.compile(r"(?<![\d/.-])(\d{1,2})\s*月\s*(\d{1,2})\s*日"
                      r"(?:[^\d\n]{0,6}(\d{1,2}):(\d{2}))?")


def _lines(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


def _hm(secs: int) -> str:
    h, rem = divmod(int(secs), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _labeled_number(lines: list[str], label_re: re.Pattern,
                    lo: float, hi: float, lookahead: int = 2) -> tuple[float, str] | None:
    """标签附近第一个落在 [lo, hi] 的数。

    同一行有多个「标签 + 值」时只看标签之后的文字（「平均心率 152 最大心率 178」
    取最大心率时不能取到前面的 152）。
    """
    for i, ln in enumerate(lines):
        m = label_re.search(ln)
        if not m:
            continue
        for j in range(i, min(i + 1 + lookahead, len(lines))):
            seg = lines[j][m.end():] if j == i else lines[j]
            for num in _NUMBER.finditer(seg):
                v = float(num.group(0).replace(",", ""))
                if lo <= v <= hi:
                    return v, lines[j].strip()
    return None


def _duration_at(lines: list[str], label_re: re.Pattern) -> tuple[int, str] | None:
    """标签附近的时长（h:mm:ss > mm:ss > N 分钟）。"""
    for i, ln in enumerate(lines):
        m = label_re.search(ln)
        if not m:
            continue
        for j in range(i, min(i + 3, len(lines))):
            seg = lines[j][m.end():] if j == i else lines[j]
            hm = _TIME_HMS.search(seg)
            if hm:
                return (int(hm.group(1)) * 3600 + int(hm.group(2)) * 60
                        + int(hm.group(3))), lines[j].strip()
            ms = _TIME_MS.search(seg)
            if ms:
                return int(ms.group(1)) * 60 + int(ms.group(2)), lines[j].strip()
            mins = re.search(r"(\d{1,3})\s*(?:分钟|min|分)\b", seg, re.IGNORECASE)
            if mins:
                return int(mins.group(1)) * 60, lines[j].strip()
    return None


def _labeled_value(lines: list[str], label_re: re.Pattern, value_re: re.Pattern,
                   lookahead: int = 2) -> re.Match | None:
    """在「标签行」及其后 N 行里找值。

    截图排版常把标签与数值分成两行（`Avg Pace` / `km` / `4.59" /km`），
    纯全局正则会串行误配，所以先按标签定位再看邻近行。
    """
    for i, ln in enumerate(lines):
        if not label_re.search(ln):
            continue
        m = value_re.search(ln)
        if m:
            return m
        for j in range(i + 1, min(i + 1 + lookahead, len(lines))):
            m = value_re.search(lines[j])
            if m:
                return m
    return None


def _distance_from_unit_line(lines: list[str]) -> tuple[float, str] | None:
    """单位单独成行时（真机 OCR 实测：「10 · 52 / Time / 52:31 / Avg Pace / km」），
    从「km」那行往回找最近的一个纯数字行当距离。"""
    for i, ln in enumerate(lines):
        if not _UNIT_ONLY.match(ln):
            continue
        for j in range(i - 1, max(-1, i - 5), -1):
            m = _BARE_NUM.match(lines[j])
            if m:
                v = float(m.group(1))
                if 0.5 <= v <= 250:
                    return v, lines[j] + " " + ln
    return None


def normalize_text(text: str) -> str:
    """OCR 原文 → 可正则的规范文本。

    处理三类噪声：全角字符（NFKC）、中英文标点混读、数字与小数点之间被 OCR
    拆出的空格（实测「10.52」→「10 · 52」、「52:31」→「52 ： 31」）。
    """
    s = unicodedata.normalize("NFKC", text or "")
    s = "".join(_PUNCT_MAP.get(ch, ch) for ch in s)
    s = re.sub(r"(?<=\d)[ \t]+(?=[\d:.'\",])", "", s)
    s = re.sub(r"(?<=[\d:.'\",])[ \t]+(?=\d)", "", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    return s


def _num(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# 数值行的特征：带时间 `52:36`，或「数字+计量单位」。这类行是数据不是标题，
# 不能被当成活动名（否则「用时 50:00」会变成活动名，看着像识别错了）。
_DATA_LINE = re.compile(
    rf"\d{{1,3}}:\d{{2}}|\d[ \t]*(?:{_KM}|{_BPM}|{_SPM}|{_KCAL}|{_MIN}|{_M})\b",
    re.IGNORECASE)


def _looks_like_data_line(ln: str) -> bool:
    return bool(_DATA_LINE.search(ln))


def parse_activity_text(raw: str) -> dict:
    """从识别文本里抽出活动字段。返回 {fields, matched, warnings}。

    fields 直接可喂给 activity_edit.build_row；matched 记录每个字段命中的
    原文片段（界面回显「识别到：…」）；warnings 列出存疑之处。
    """
    text = normalize_text(raw)
    lines = _lines(text)
    fields: dict = {}
    matched: dict[str, str] = {}
    warnings: list[str] = []

    def find(pat: str) -> re.Match | None:
        return re.search(pat, text, re.IGNORECASE)

    # --- 日期/时间：先读，再从扫描文本里挖掉 ---
    # 「10月20日 07:12」里的 07:12 会被下面的时长/配速兜底正则当成 7分12秒 /
    # 7:12 配速（432 s/km 恰在合法域内），所以必须先把日期占位抹掉再扫。
    date_span = None
    m = _DATE_YMD.search(text)
    if m:
        y, mo, dd = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 2000 <= y <= datetime.now().year + 1 and 1 <= mo <= 12 and 1 <= dd <= 31:
            date_span = m.span()
            stamp = f"{y:04d}-{mo:02d}-{dd:02d}"
            if m.group(4):
                stamp += f" {int(m.group(4)):02d}:{int(m.group(5)):02d}"
            fields["start_local"] = stamp
            matched["start_local"] = m.group(0).strip()
    if "start_local" not in fields:
        m = _DATE_MD.search(text)
        if m and 1 <= int(m.group(1)) <= 12 and 1 <= int(m.group(2)) <= 31:
            date_span = m.span()
            year = datetime.now().year
            mo, dd = int(m.group(1)), int(m.group(2))
            # 只有月日：按当年处理；若落在未来（截图是去年的），往前推一年
            if (mo, dd) > (datetime.now().month, datetime.now().day):
                year -= 1
            stamp = f"{year:04d}-{mo:02d}-{dd:02d}"
            if m.group(3):
                stamp += f" {int(m.group(3)):02d}:{int(m.group(4)):02d}"
            fields["start_local"] = stamp
            matched["start_local"] = m.group(0).strip()
            warnings.append(f"截图日期没写年份，已按 {year} 年处理，请核对")
    scan_text = text
    if date_span:
        scan_text = (text[:date_span[0]] + " " * (date_span[1] - date_span[0])
                     + text[date_span[1]:])
    scan_lines = _lines(scan_text)

    # --- 距离 ---
    # 数字与单位之间只允许同行空白（[ \t]* 而非 \s*）：用 \s* 会跨行走，
    # 真机实测「用时 50:00\n心率 300」里 "00" 会被当成心率值、单位取到下一行的
    # 「心率」→ 读出 avg_hr=0。
    m = find(rf"(\d{{1,3}}(?:\.\d{{1,3}})?)[ \t]*{_KM}")
    if m:
        fields["distance_m"] = round(float(m.group(1)) * 1000, 1)
        matched["distance_m"] = " ".join(m.group(0).split())
    else:
        unit_line = _distance_from_unit_line(lines)
        if unit_line:
            fields["distance_m"] = round(unit_line[0] * 1000, 1)
            matched["distance_m"] = unit_line[1]
        else:
            m = find(rf"(\d{{1,3}}[,.]?\d{{0,3}})[ \t]*{_M}\b")
            if m and float(m.group(1).replace(",", "")) >= 500:
                fields["distance_m"] = round(float(m.group(1).replace(",", "")), 1)
                matched["distance_m"] = m.group(0).strip()

    # --- 用时：运动时间（去停表）优先，其次总用时，最后全文兜底 ---
    moving = _duration_at(scan_lines, _MOVING_LABEL)
    elapsed = _duration_at(scan_lines, _ELAPSED_LABEL)
    if moving and elapsed and abs(moving[0] - elapsed[0]) > max(30, moving[0] * 0.02):
        fields["duration_s"] = moving[0]
        matched["duration_s"] = moving[1]
        warnings.append(
            f"截图同时有运动时间 {_hm(moving[0])} 与总用时 {_hm(elapsed[0])}，"
            "已按运动时间计（停表时段不计）")
    elif moving or elapsed:
        v, src = moving or elapsed
        fields["duration_s"] = v
        matched["duration_s"] = src
    else:
        m = _TIME_HMS.search(scan_text)
        if m:
            fields["duration_s"] = (int(m.group(1)) * 3600 + int(m.group(2)) * 60
                                    + int(m.group(3)))
            matched["duration_s"] = m.group(0)
        else:
            m = _TIME_MS.search(scan_text)
            if m:
                fields["duration_s"] = int(m.group(1)) * 60 + int(m.group(2))
                matched["duration_s"] = m.group(0)
            else:
                m = re.search(rf"(\d{{1,3}})[ \t]*{_MIN}", scan_text)
                if m:
                    fields["duration_s"] = int(m.group(1)) * 60
                    matched["duration_s"] = m.group(0).strip()

    # --- 配速：优先带 /km 或 配速 标签的行，避免把用时/距离当配速 ---
    def _pace_candidates() -> list[re.Match]:
        out: list[re.Match] = []
        for ln in scan_lines:
            if not _PACE_LABEL.search(ln):
                continue
            for mm in _PACE.finditer(ln):
                out.append(mm)
        if not out:
            # 无标签时的兜底：跳过长得像「距离」「用时」的行，否则「10.00 km」
            # 里的 10.00 会被读成 10:00/km（600 s/km 恰好在合法域内，守卫拦不住）
            for ln in scan_lines:
                if re.search(rf"{_KM}|{_BPM}|{_SPM}", ln, re.IGNORECASE):
                    continue
                for mm in _PACE.finditer(ln):
                    out.append(mm)
        return out

    pace_m = None
    for cand in _pace_candidates():
        secs = int(cand.group(1)) * 60 + int(cand.group(2))
        if cand.group(0) == matched.get("duration_s"):
            continue
        if 120 <= secs <= 900:
            pace_m = cand
            break
    if pace_m:
        secs = int(pace_m.group(1)) * 60 + int(pace_m.group(2))
        fields["avg_pace_s_km"] = secs
        matched["avg_pace_s_km"] = pace_m.group(0)

    # --- 心率：最大心率与平均心率分开认（都带 bpm 时不能都塞给 avg_hr）---
    mx = _labeled_number(scan_lines, _MAX_HR_LABEL, 60, 230)
    if mx:
        fields["max_hr"] = mx[0]
        matched["max_hr"] = mx[1]
    avg = _labeled_number(scan_lines, _AVG_HR_LABEL, 60, 230)
    if avg:
        fields["avg_hr"] = avg[0]
        matched["avg_hr"] = avg[1]
    else:
        for m in re.finditer(rf"(\d{{2,3}})[ \t]*{_BPM}", scan_text):
            v = float(m.group(1))
            if not (60 <= v <= 230):
                warnings.append(f"心率 {v:.0f} 不合常理，已忽略")
                continue
            if mx and abs(v - mx[0]) < 0.5:
                continue
            fields["avg_hr"] = v
            matched["avg_hr"] = m.group(0).strip()
            break

    # --- 步频：有的品牌只写「步频 176」不带单位 ---
    cad = _labeled_number(scan_lines, _CADENCE_LABEL, 120, 240)
    if cad is None:
        m = re.search(rf"(\d{{2,3}})[ \t]*{_SPM}", scan_text, re.IGNORECASE)
        if m and 120 <= float(m.group(1)) <= 240:
            cad = (float(m.group(1)), m.group(0).strip())
    if cad:
        fields["avg_cadence"] = cad[0]
        matched["avg_cadence"] = cad[1]

    # --- 累计爬升 ---
    elev = _labeled_number(scan_lines, _ELEV_LABEL, 1, 5000)
    if elev:
        fields["elevation_gain_m"] = round(elev[0], 1)
        matched["elevation_gain_m"] = elev[1]

    # --- 步幅 ---
    m = find(rf"(\d\.\d{{1,2}})[ \t]*{_M}\b")
    if m:
        v = _num(m.group(1))
        if v and 0.5 <= v <= 2.5:
            fields["stride_length_m"] = v
            matched["stride_length_m"] = m.group(0).strip()

    # --- 热量 ---
    m = find(rf"(\d{{2,4}})[ \t]*{_KCAL}")
    if m:
        fields["calories"] = int(m.group(1))
        matched["calories"] = m.group(0).strip()

    # --- 主观感受 / 用力程度 ---
    m2 = find(r"(?:感受|感觉|体感|feel)[^\d\n]{0,6}(\d{1,3})")
    if m2:
        fields["feel"] = ae.norm_feel(m2.group(1))
        matched["feel"] = m2.group(0).strip()
    m3 = find(r"(?:RPE|用力|强度|费力)[^\d\n]{0,6}(\d{1,3})")
    if m3:
        fields["rpe"] = ae.norm_rpe(m3.group(1))
        matched["rpe"] = m3.group(0).strip()

    # --- 名称：第一行若有中文/字母且不像数值行，当标题 ---
    for ln in scan_lines[:3]:
        if _looks_like_data_line(ln) or _DATE_YMD.search(ln) or _DATE_MD.search(ln):
            continue
        if not re.fullmatch(r"[\d:.'\",]+", ln):
            fields["name"] = ln[:40]
            matched["name"] = ln[:40]
            break

    if "distance_m" not in fields and "duration_s" not in fields:
        warnings.append("没识别到距离或用时，请手动补全")
    if fields.get("avg_hr") and not (60 <= fields["avg_hr"] <= 230):
        warnings.append(f"心率 {fields['avg_hr']:.0f} 不合常理，请核对")
        fields.pop("avg_hr", None)
    if fields.get("distance_m") and fields.get("duration_s"):
        pace = ae.derive_pace(fields["distance_m"], fields["duration_s"])
        if fields.get("avg_pace_s_km") and pace \
                and abs(pace - fields["avg_pace_s_km"]) > 90:
            warnings.append(
                f"配速与「距离/用时」不一致（算得 {int(pace) // 60}:{int(pace) % 60:02d}），"
                "已按距离与用时为准")
        if pace:
            fields["avg_pace_s_km"] = pace
    return {"fields": fields, "matched": matched, "warnings": warnings,
            "raw_text": raw, "normalized": text}


def _script_path() -> Path:
    """把内嵌脚本落到数据目录（内容变了才重写），打包后同样可用。"""
    p = config.DATA_DIR / "ocr_win.ps1"
    body = _PS_SCRIPT.lstrip("\n")
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
    stamp = p.with_suffix(".ps1.sha")
    try:
        if p.exists() and stamp.exists() and stamp.read_text().strip() == digest:
            return p
    except OSError:
        pass
    config.ensure_dirs()
    p.write_text(body, encoding="ascii")
    try:
        stamp.write_text(digest)
    except OSError:
        pass
    return p


def recognize_text(image_path: str | Path) -> str:
    """调用 Windows OCR 返回识别文本。失败抛 RuntimeError（调用方转成人话）。

    截图识别依赖 Windows 自带的 Windows.Media.Ocr（PowerShell WinRT 投影）：
    macOS / Linux 上不可用，明确报错，其余核心功能（数据同步/评估/课表/教练）不受影响。
    """
    import sys as _sys
    if _sys.platform != "win32":
        raise RuntimeError("截图识别目前仅支持 Windows（系统自带 OCR）；当前系统请改用手动填写或导入 FIT / CSV 文件")
    path = Path(image_path)
    if not path.exists():
        raise RuntimeError(f"图片不存在：{path}")
    if path.suffix.lower() not in IMAGE_SUFFIXES:
        raise RuntimeError(f"不支持的图片格式：{path.suffix}")
    script = _script_path()
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-File", str(script), str(path)],
            capture_output=True, timeout=OCR_TIMEOUT_S,
        )
    except FileNotFoundError as e:
        raise RuntimeError("本机找不到 powershell.exe，无法识别截图") from e
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("识别超时，请换一张更小/更清晰的截图") from e
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    err = proc.stderr.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        if "NO_OCR_ENGINE" in err:
            raise RuntimeError("系统没有可用的 OCR 语言包（设置 → 时间和语言 → 语言）")
        log.warning("OCR 退出码 %s：%s", proc.returncode, err[:400])
        raise RuntimeError(f"识别失败：{err[:200] or '未知错误'}")
    return out


def recognize_activity(image_path: str | Path) -> dict:
    """截图 → 字段。识别不出任何字段时抛 RuntimeError，避免静默写垃圾数据。"""
    raw = recognize_text(image_path)
    if not raw.strip():
        raise RuntimeError("这张图里没读到文字（尽量截跑步 App 的成绩页，别截太糊）")
    parsed = parse_activity_text(raw)
    parsed["image"] = str(image_path)
    if not (_MEASURE_FIELDS & set(parsed["fields"])):
        raise RuntimeError("读到了文字但认不出成绩字段，请手动填写")
    return parsed
