"""Work folders written by older (Turkish-key) bdpack versions must still load."""
import json

from bdpack.legacy import record_en
from bdpack.pipeline import RECORD_NAME, load_record, record_verified

LEGACY = {
    "arac": "bdpack 0.1.0", "dava": "CASE-1", "operator": "op",
    "baslangic": "2026-11-30T10:00:00+0300", "sikistirma_sure_sn": 12.5,
    "yontem": "deflate_fast", "paralel_isci": 4, "ozet_algoritmasi": "SHA-1",
    "dogrulanmis": True, "dogrulama": "iki okuma aynı",
    "araclar": {"7z": {"yol": "C:/7z.exe", "surum": "7-Zip 22.01", "sha1": "ab"}},
    "kaynak_bilgi": [{"yol": "C:/img.bin", "bayt": 10, "degistirilme": "x",
                      "sha1": "cd", "okuma_kipi": "önbelleksiz"}],
    "kaynaklar": [{"ad": "img.bin", "bayt": 10, "sha1": "cd",
                   "parcalar": [{"ad": "0001-img.bin.zip", "bayt": 3, "baslangic": 0,
                                 "uzunluk": 10, "ham_sha1": "ef", "zip_sha1": "01"}]}],
    "kaynak_toplam_bayt": 10, "zip_toplam_bayt": 3,
}


def test_record_en_translates_keys_and_keeps_values():
    r = record_en(LEGACY)
    assert r["case"] == "CASE-1" and r["started"] == "2026-11-30T10:00:00+0300"
    assert r["verified"] is True and r["verification"] == "iki okuma aynı"   # values kept
    p = r["sources"][0]["parts"][0]
    assert p == {"name": "0001-img.bin.zip", "size": 3, "offset": 0, "length": 10,
                 "raw_sha1": "ef", "zip_sha1": "01"}
    assert r["tools"]["7z"]["version"] == "7-Zip 22.01"
    assert r["source_info"][0]["read_mode"] == "önbelleksiz"


def test_load_record_reads_legacy_compression_record(tmp_path):
    (tmp_path / "sikistirma_kaydi.json").write_text(json.dumps(LEGACY), encoding="utf-8")
    (tmp_path / "parts_iso").mkdir()
    (tmp_path / "parts_iso" / "0001-img.bin.zip").write_bytes(b"abc")
    r = load_record(tmp_path)
    assert r["zip_total_bytes"] == 3 and record_verified(r)
    assert r["imported_from"] == "sikistirma_kaydi.json"
    assert (tmp_path / "sikistirma_kaydi.json").exists()            # legacy file untouched
    saved = json.loads((tmp_path / RECORD_NAME).read_text(encoding="utf-8"))
    assert "kaynaklar" not in saved and saved["sources"][0]["parts"][0]["offset"] == 0


def test_compression_refuses_sources_with_the_same_name(tmp_path):
    import pytest

    from bdpack.pipeline import compress_sources
    for sub in ("a", "b"):
        (tmp_path / sub).mkdir()
        (tmp_path / sub / "Image.bin").write_bytes(b"x")
    with pytest.raises(RuntimeError, match="same file name"):
        compress_sources([tmp_path / "a" / "Image.bin", tmp_path / "b" / "image.BIN"],
                         tmp_path / "work")
    assert not (tmp_path / "work").exists()          # stopped before touching anything
