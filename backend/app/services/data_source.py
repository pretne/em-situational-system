"""Data source resolution with cache/fallback metadata for reproducible experiments."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app.config import settings
from app.models.schemas import DataSourceInfo


class DataSourceService:
    def __init__(self, cache_dir: Path | None = None):
        self.cache_dir = cache_dir or settings.data_dir / "cache" / "tle"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def resolve_tle(self, source: str, scenario_dir: Path) -> tuple[str, DataSourceInfo]:
        if source.startswith(("http://", "https://")):
            return self._resolve_remote_tle(source)

        path = Path(source)
        if not path.is_absolute():
            path = scenario_dir / path
        text = path.read_text(encoding="utf-8")
        stat = path.stat()
        fetched_at = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
        return text, DataSourceInfo(
            source=str(path),
            source_type="local_file",
            fetched_at=fetched_at,
            cache_status="local",
            data_version=self._hash_text(text),
            detail="Loaded from local TLE file",
            cache_path=str(path),
        )

    def describe_embedded_tle(self, tle_text: str) -> DataSourceInfo:
        return DataSourceInfo(
            source="embedded_tle",
            source_type="embedded",
            fetched_at=datetime.now(timezone.utc),
            cache_status="embedded",
            data_version=self._hash_text(tle_text),
            detail="Loaded from scenario-embedded TLE text",
        )

    def _resolve_remote_tle(self, source: str) -> tuple[str, DataSourceInfo]:
        cache_key = hashlib.sha1(source.encode("utf-8")).hexdigest()[:16]
        tle_path = self.cache_dir / f"{cache_key}.tle"
        meta_path = self.cache_dir / f"{cache_key}.json"
        fetched_at = datetime.now(timezone.utc)
        try:
            response = httpx.get(source, timeout=15.0, follow_redirects=True)
            response.raise_for_status()
            text = response.text
            info = DataSourceInfo(
                source=source,
                source_type="online_tle",
                fetched_at=fetched_at,
                cache_status="fresh",
                data_version=self._hash_text(text),
                detail="Fetched from online source",
                cache_path=str(tle_path),
            )
            tle_path.write_text(text, encoding="utf-8")
            meta_path.write_text(json.dumps(info.model_dump(mode="json"), ensure_ascii=False, indent=2), encoding="utf-8")
            return text, info
        except Exception as exc:
            if tle_path.exists():
                text = tle_path.read_text(encoding="utf-8")
                if meta_path.exists():
                    cached_info = DataSourceInfo(**json.loads(meta_path.read_text(encoding="utf-8")))
                else:
                    cached_info = DataSourceInfo(
                        source=source,
                        source_type="online_tle",
                        fetched_at=None,
                        cache_status="stale_fallback",
                        data_version=self._hash_text(text),
                        detail="Loaded from cached TLE snapshot",
                        cache_path=str(tle_path),
                    )
                cached_info.cache_status = "stale_fallback"
                cached_info.detail = f"Remote fetch failed, using cache: {exc}"
                return text, cached_info
            raise

    @staticmethod
    def _hash_text(text: str) -> str:
        return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
