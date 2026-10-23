"""手动导入编排：FIT/CSV/TCX/GPX → RawActivity → 归档原文件 → DB upsert（去重）。"""
from __future__ import annotations

import logging
import shutil
from pathlib import Path

from .. import config
from ..db.repos import activity_repo
from ..utils import filehash
from .adapter import RawActivity
from .csv_importer import parse_csv
from .fit_importer import parse_fit
from .xml_importer import parse_gpx, parse_tcx

log = logging.getLogger(__name__)


def _raw_to_row(a: RawActivity, source: str, external_id: str, file_path: str | None) -> dict:
    return {
        "source": source,
        "external_id": external_id,
        "file_path": file_path,
        "name": a.name,
        "sport": a.sport,
        "start_ts": a.start_ts,
        "tz_offset_min": a.tz_offset_min,
        "duration_s": a.duration_s,
        "distance_m": a.distance_m,
        "avg_pace_s_km": a.avg_pace_s_km,
        "avg_hr": a.avg_hr,
        "max_hr": a.max_hr,
        "avg_cadence": a.avg_cadence,
        "max_cadence": a.max_cadence,
        "elevation_gain_m": a.elevation_gain_m,
        "elevation_loss_m": a.elevation_loss_m,
        "calories": a.calories,
        "laps_json": __import__("json").dumps(a.laps, ensure_ascii=False) if a.laps else None,
        "has_samples": 1 if a.samples else 0,
    }


def _persist(activity: RawActivity, source: str, external_id: str,
             file_path: str | None) -> tuple[int, bool]:
    row = _raw_to_row(activity, source, external_id, file_path)
    aid, created = activity_repo.upsert_activity(row)
    if activity.samples:
        activity_repo.save_samples(aid, [
            (s.get("t_offset_s"), s.get("hr"), s.get("speed_mps"), s.get("cadence"), s.get("altitude_m"))
            for s in activity.samples
        ])
    return aid, created


def _archive(path: Path) -> Path:
    """原文件归档到 %APPDATA%\\RunTrainer\\raw\\<sha256 前 16 位>_<原名>（数据目录沿用原名）。"""
    config.ensure_dirs()
    digest = filehash.sha256_file(path)[:16]
    dest = config.RAW_DIR / f"{digest}_{path.name}"
    if not dest.exists():
        shutil.copy2(path, dest)
    return dest


def _is_junk(a: RawActivity) -> bool:
    """误触记录：不足 45 秒或距离为 0，不计入训练量。"""
    return (a.duration_s or 0) < 45 or (a.distance_m or 0) <= 0


def import_fit_file(path: Path | str) -> dict:
    path = Path(path)
    activity = parse_fit(path)
    if _is_junk(activity):
        log.info("FIT 跳过 %s：时长 %ss / 距离 %sm 视为误触记录",
                 path.name, activity.duration_s, activity.distance_m)
        return {"activity_id": None, "created": False, "name": activity.name,
                "skipped": "时长过短或距离为 0"}
    dest = _archive(path)
    digest = filehash.sha256_file(path)
    external_id = f"{digest[:16]}_{activity.start_ts}"
    aid, created = _persist(activity, "fit", external_id, str(dest))
    log.info("FIT 导入 %s (id=%s, 新建=%s)", path.name, aid, created)
    return {"activity_id": aid, "created": created, "name": activity.name}


def import_csv_file(path: Path | str) -> list[dict]:
    path = Path(path)
    activities = parse_csv(path)
    dest = _archive(path)
    results = []
    for a in activities:
        if _is_junk(a):
            results.append({"activity_id": None, "created": False, "name": a.name,
                            "skipped": "时长过短或距离为 0"})
            continue
        digest = filehash.sha256_text(f"{a.start_ts}|{a.distance_m}|{a.duration_s}|{a.name}")
        external_id = f"{digest[:16]}_{a.start_ts}"
        aid, created = _persist(a, "csv", external_id, str(dest))
        results.append({"activity_id": aid, "created": created, "name": a.name})
    log.info("CSV 导入 %s 共 %s 条", path.name, len(results))
    return results


def import_xml_file(path: Path | str) -> list[dict]:
    """TCX / GPX 导入（一对多：TCX 一次导出可能含多次活动）。

    这两个格式覆盖佳明、COROS、Suunto、Polar、Zepp、华为运动健康、Strava
    的公共导出，换表后不必等某家 API 接入也能把历史导进来。
    """
    path = Path(path)
    suffix = path.suffix.lower()
    source = suffix.lstrip(".")
    acts = parse_tcx(path) if suffix == ".tcx" else [parse_gpx(path)]
    acts = [a for a in acts if a is not None]
    if not acts:
        return [{"activity_id": None, "created": False, "name": path.stem,
                 "skipped": "文件里没有可识别的活动"}]
    dest = _archive(path)
    digest = filehash.sha256_file(path)
    results = []
    for i, a in enumerate(acts):
        if _is_junk(a):
            results.append({"activity_id": None, "created": False, "name": a.name,
                            "skipped": "时长过短或距离为 0"})
            continue
        # 同文件多次活动靠序号区分，否则后一条会覆盖前一条
        external_id = f"{digest[:16]}_{a.start_ts}" + (f"_{i}" if len(acts) > 1 else "")
        aid, created = _persist(a, source, external_id, str(dest))
        results.append({"activity_id": aid, "created": created, "name": a.name})
    log.info("%s 导入 %s 共 %s 条", source.upper(), path.name, len(results))
    return results


def import_files(paths: list[str]) -> dict:
    """批量导入，按扩展名路由。返回汇总。"""
    imported, skipped, errors = 0, 0, []
    for p in paths:
        path = Path(p)
        try:
            if path.suffix.lower() == ".fit":
                r = import_fit_file(path)
                imported += 1 if r["created"] else 0
                skipped += 0 if r["created"] else 1
            elif path.suffix.lower() == ".csv":
                for r in import_csv_file(path):
                    imported += 1 if r["created"] else 0
                    skipped += 0 if r["created"] else 1
            elif path.suffix.lower() in (".tcx", ".gpx"):
                for r in import_xml_file(path):
                    imported += 1 if r["created"] else 0
                    skipped += 0 if r["created"] else 1
            else:
                errors.append(f"{path.name}: 不支持的文件类型")
        except Exception as e:
            log.exception("导入失败 %s", p)
            errors.append(f"{path.name}: {e}")
    return {"imported": imported, "skipped": skipped, "errors": errors}
