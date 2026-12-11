"""Read records written by older bdpack versions (Turkish keys and file names).

bdpack writes English keys and file names only. Work folders produced before
08.12.2026 hold `sikistirma_kaydi.json` / `uretim_tutanagi.json` with Turkish
keys; `record_en` translates them so those jobs can continue without
recompressing. Values are never changed, only keys.
"""
from __future__ import annotations

#: Older record file names → current names
LEGACY_FILES = {
    "sikistirma_kaydi.json": "compression_record.json",
    "uretim_tutanagi.json": "production_record.json",
}

#: Turkish key → English key (same table the 08.12.2026 rename used)
LEGACY_KEYS = {
    "parcalar": "parts", "kaynaklar": "sources", "bayt": "size", "kaynak": "source",
    "diskler": "discs", "ad": "name", "onarilir": "repairable", "kullanilan": "used",
    "kesin": "exact", "dayaniklilik": "durability", "araclar": "tools", "arac": "tool",
    "yontem": "method", "yol": "path", "tur": "kind", "surum": "version",
    "rastgele_pct": "random_pct", "paralel_isci": "parallel_workers", "kod": "code",
    "kaynak_bilgi": "source_info", "disk_ayrinti": "disc_details",
    "zip_toplam_bayt": "zip_total_bytes", "uzunluk": "length",
    "radyal_1mm_uzunluk_mm": "radial_1mm_length_mm", "merkezden": "from_center",
    "kenardan": "from_edge", "kaynak_toplam_bayt": "source_total_bytes",
    "yuk_sektor": "payload_sectors", "veri_bayt": "data_bytes",
    "sikistirma_sure_sn": "compress_seconds", "okuma_kipi": "read_mode",
    "merkez_halka_1mm": "center_ring_1mm", "kesintisiz_pct": "contiguous_pct",
    "imaj_bitis_r_mm": "image_end_r_mm", "halka_ic_mm": "ring_inner_mm",
    "halka_dis_mm": "ring_outer_mm", "ecc_bayt": "ecc_bytes", "disk_sayisi": "disc_count",
    "disk": "disc", "veri_bitis_r_mm": "data_end_r_mm", "veri_bandi": "data_band_mm",
    "sure_sn": "duration_s", "parametreler": "parameters", "olusturma_utc": "created_utc",
    "model_hata": "model_error", "merkez_radyal_1mm": "center_radial_1mm",
    "kopya": "copy", "kesintisiz_bayt": "contiguous_bytes", "katman_sektor": "layer_sectors",
    "hata": "error", "gruplar": "groups", "fazlalik_pct": "redundancy_pct",
    "en_dolu_bayt": "fullest_bytes", "dogrulanmis": "verified", "dogrulama": "verification",
    "degistirilme": "modified", "cok_cizik": "multi_scratch", "bicim": "format",
    "surucu_duzeltme_mm": "drive_correction_mm", "sektor_iz_mm": "sector_track_mm",
    "sektor": "sectors", "ozet_algoritmasi": "hash_algorithm",
    "ortam_sektor": "medium_sectors", "kayip_sektor": "lost_sectors",
    "iz_araligi_um": "track_pitch_um", "imaj_sektor": "image_sectors",
    "her_desen_garanti_sektor": "any_pattern_guarantee_sectors", "harita": "disc_map",
    "ham_sha256": "raw_sha256", "ham_sha1": "raw_sha1", "grafik": "chart",
    "genislik_mm": "width_mm", "en_kotu_olumcul_sektor": "worst_case_fatal_sectors",
    "en_az_roots": "min_roots", "ecc_blok_iz_mm": "ecc_block_track_mm",
    "dayaniklilik_kaynaklari": "durability_sources", "dagitim": "distribution",
    "blok_tolerans_pct": "block_tolerance_pct", "blok_basina_en_cok": "max_per_block",
    "blok_basina": "per_block", "bitis": "finished_at", "ecc_blok": "ecc_blocks",
    "kesintisiz_sektor": "contiguous_sectors", "onerilen": "recommended",
    "ortam_bayt": "medium_bytes", "uyarilar": "warnings", "dava": "case",
}


def record_en(obj, _top: bool = True):
    """Translate a legacy (Turkish-key) record recursively to English keys.

    `baslangic` is the job start time at the top level and a byte offset inside
    part entries, so it maps to `started` and `offset` respectively.
    """
    if isinstance(obj, list):
        return [record_en(x, False) for x in obj]
    if not isinstance(obj, dict):
        return obj
    out = {}
    for k, v in obj.items():
        if k == "baslangic":
            nk = "started" if _top else "offset"
        else:
            nk = LEGACY_KEYS.get(k, k)
        out[nk] = record_en(v, False)
    return out
