"""TCX / GPX 导入：解析字段、采样、路由与跨来源去重。"""
from __future__ import annotations

import pytest

from runtrainer.db.repos import activity_repo
from runtrainer.garmin import import_service
from runtrainer.garmin.xml_importer import parse_gpx, parse_tcx

TCX = """<?xml version="1.0" encoding="UTF-8"?>
<TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2">
 <Activities>
  <Activity Sport="Running">
   <Id>2026-10-20T06:00:00Z</Id>
   <Lap StartTime="2026-10-20T06:00:00Z">
    <TotalTimeSeconds>3000</TotalTimeSeconds>
    <DistanceMeters>10000</DistanceMeters>
    <Calories>650</Calories>
    <AverageHeartRateBpm><Value>150</Value></AverageHeartRateBpm>
    <MaximumHeartRateBpm><Value>176</Value></MaximumHeartRateBpm>
    <Cadence>85</Cadence>
    <Track>
     <Trackpoint>
      <Time>2026-10-20T06:00:00Z</Time><DistanceMeters>0</DistanceMeters>
      <AltitudeMeters>10</AltitudeMeters>
      <HeartRateBpm><Value>120</Value></HeartRateBpm>
     </Trackpoint>
     <Trackpoint>
      <Time>2026-10-20T06:16:40Z</Time><DistanceMeters>5000</DistanceMeters>
      <AltitudeMeters>25</AltitudeMeters>
      <HeartRateBpm><Value>150</Value></HeartRateBpm>
     </Trackpoint>
     <Trackpoint>
      <Time>2026-10-20T06:33:20Z</Time><DistanceMeters>10000</DistanceMeters>
      <AltitudeMeters>12</AltitudeMeters>
      <HeartRateBpm><Value>160</Value></HeartRateBpm>
     </Trackpoint>
    </Track>
   </Lap>
  </Activity>
 </Activities>
</TrainingCenterDatabase>
"""

GPX = """<?xml version="1.0" encoding="UTF-8"?>
<gpx xmlns="http://www.topografix.com/GPX/1/1"
     xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1"
     version="1.1">
 <trk>
  <name>Morning Run</name>
  <type>running</type>
  <trkseg>
   <trkpt lat="30.2741" lon="120.1551">
    <ele>10.0</ele><time>2026-10-20T06:00:00Z</time>
    <extensions><gpxtpx:TrackPointExtension><gpxtpx:hr>140</gpxtpx:hr>
    </gpxtpx:TrackPointExtension></extensions>
   </trkpt>
   <trkpt lat="30.2831" lon="120.1551">
    <ele>15.0</ele><time>2026-10-20T06:01:40Z</time>
    <extensions><gpxtpx:TrackPointExtension><gpxtpx:hr>148</gpxtpx:hr>
    </gpxtpx:TrackPointExtension></extensions>
   </trkpt>
  </trkseg>
 </trk>
</gpx>
"""


@pytest.fixture
def tcx_file(tmp_path):
    p = tmp_path / "run.tcx"
    p.write_text(TCX, encoding="utf-8")
    return p


@pytest.fixture
def gpx_file(tmp_path):
    p = tmp_path / "run.gpx"
    p.write_text(GPX, encoding="utf-8")
    return p


class TestParseTcx:
    def test_totals_and_samples(self, tcx_file):
        acts = parse_tcx(tcx_file)
        assert len(acts) == 1
        a = acts[0]
        assert a.sport == "running"
        assert a.duration_s == 3000
        assert a.distance_m == 10000
        assert a.avg_hr == 150
        assert a.max_hr == 176
        assert a.calories == 650
        assert a.avg_cadence == 85
        assert a.avg_pace_s_km == pytest.approx(300, abs=0.1)
        assert len(a.samples) == 3
        # 相邻点距离/时间差推速度：5 km / 1000 s = 5 m/s
        assert a.samples[1]["speed_mps"] == pytest.approx(5, abs=0.1)
        # 爬升/下降来自逐点海拔
        assert a.elevation_gain_m == pytest.approx(15, abs=0.6)
        assert a.elevation_loss_m == pytest.approx(13, abs=0.6)
        assert a.laps[0]["distance_m"] == 10000


class TestParseGpx:
    def test_track_fields(self, gpx_file):
        a = parse_gpx(gpx_file)
        assert a is not None
        assert a.name == "Morning Run"
        assert a.sport == "running"
        assert a.duration_s == 100
        # 0.009° 纬度 ≈ 1001 m
        assert a.distance_m == pytest.approx(1001, abs=15)
        assert a.avg_hr == pytest.approx(144, abs=1)
        assert len(a.samples) == 2
        assert a.samples[1]["speed_mps"] == pytest.approx(10, abs=0.3)

    def test_no_trackpoint_returns_none(self, tmp_path):
        p = tmp_path / "empty.gpx"
        p.write_text('<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1"/>',
                     encoding="utf-8")
        assert parse_gpx(p) is None


class TestImportService:
    def test_import_tcx_lands_in_db(self, tcx_file):
        rows = import_service.import_xml_file(tcx_file)
        assert len(rows) == 1 and rows[0]["created"] is True
        a = activity_repo.get_activity(rows[0]["activity_id"])
        assert a["source"] == "tcx"
        assert a["distance_m"] == 10000
        assert a["has_samples"] == 1

    def test_reimport_same_file_is_deduped(self, tcx_file):
        import_service.import_xml_file(tcx_file)
        rows = import_service.import_xml_file(tcx_file)
        assert rows[0]["created"] is False
        assert activity_repo.count_activities() == 1

    def test_import_files_routes_gpx(self, gpx_file):
        r = import_service.import_files([str(gpx_file)])
        assert r["imported"] == 1 and r["errors"] == []

    def test_tcx_and_fit_of_same_run_do_not_double_count(self, tcx_file):
        """同一次跑步从两条通道进来（TCX 导出 + 其它来源）只留一条。"""
        import_service.import_xml_file(tcx_file)
        row = activity_repo.list_activities()[0]
        clone = {k: row[k] for k in (
            "name", "sport", "start_ts", "tz_offset_min", "duration_s", "distance_m",
            "avg_pace_s_km", "avg_hr", "max_hr", "calories")}
        clone.update({"source": "garmin", "external_id": "garmin-1"})
        aid, created = activity_repo.upsert_activity(clone)
        assert created is False
        assert activity_repo.count_activities() == 1
