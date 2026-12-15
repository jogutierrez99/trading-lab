"""Metadata admission for the bounded declarative Binance spot pilot. Grants no authority."""

import re
from datetime import timedelta
from io import BytesIO
from pathlib import Path

import pyarrow.parquet as pq
from pydantic import Field, model_validator

from quant_lab.candles import validate_candles
from quant_lab.history_cache import fingerprint
from quant_lab.lab_data import history_request
from trading_lab_catalog.verification import parse, read, sha

from .contracts import Identifier, Model, Period, Text
from .implementation_contracts import Hash

_SHA = re.compile(r"[a-f0-9]{64}")
_CHECKS = frozenset(
    {
        "aligned",
        "finite",
        "nonnegative_volume",
        "ohlc_bounds",
        "positive_prices",
        "sorted",
        "unique",
        "utc",
    }
)
_SOURCE = "https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/1h/"


class HistoricalDataApproval(Model):
    """Trusted host record of the operator's data access and preparation decision."""

    authorization_id: Identifier
    actor: Identifier
    bundle_path: Text
    acquisition_path: Text
    dataset_id: Hash
    parquet_sha256: Hash
    bundle_manifest_sha256: Hash
    acquisition_manifest_sha256: Hash
    train: Period
    validation: Period
    test: Period
    warmup_bars: int = Field(ge=200, le=10000)

    @model_validator(mode="after")
    def ordered_periods(self):
        if (
            any(
                not path.is_absolute() or ".." in path.parts
                for path in (Path(self.bundle_path), Path(self.acquisition_path))
            )
            or Path(self.bundle_path).name != self.dataset_id
        ):
            raise ValueError("Historical approval requires exact absolute source paths")
        if self.train.end > self.validation.start or self.validation.end > self.test.start:
            raise ValueError("Historical periods must be ordered and non-overlapping")
        return self

    def verify_metadata(self, evidence):
        for field in (
            "dataset_id",
            "parquet_sha256",
            "bundle_manifest_sha256",
            "acquisition_manifest_sha256",
        ):
            if getattr(self, field) != evidence[field]:
                raise ValueError("HISTORICAL_DATA_APPROVAL_IDENTITY_MISMATCH")
        request = history_request(evidence["request"])
        for period in (self.train, self.validation, self.test):
            if (
                period.start - timedelta(hours=self.warmup_bars) < request.download_start
                or period.end > request.end
                or any(d.minute or d.second or d.microsecond for d in (period.start, period.end))
            ):
                raise ValueError("HISTORICAL_STUDY_COVERAGE_OR_WARMUP")


def capture_approved_spot_bundle(approval):
    """Host-only read of exact approved paths. Check the two manifests before the Parquet."""
    if type(approval) is not HistoricalDataApproval:
        raise TypeError("HISTORICAL_DATA_APPROVAL_REQUIRED")
    approval = HistoricalDataApproval.model_validate(approval.model_dump())
    directory = Path(approval.bundle_path)
    bundle = read(directory / "manifest.json", limit=256 * 1024)
    acquisition = read(Path(approval.acquisition_path), limit=256 * 1024)
    approval.verify_metadata(
        inspect_spot_metadata(
            bundle,
            acquisition,
            bundle_sha256=approval.bundle_manifest_sha256,
            acquisition_sha256=approval.acquisition_manifest_sha256,
        )
    )
    parquet = read(directory / "candles.parquet", limit=512 * 1024)
    if sha(parquet) != approval.parquet_sha256:
        raise ValueError("HISTORICAL_PARQUET_IDENTITY_MISMATCH")
    return parquet, bundle, acquisition


def _pinned_manifest(raw, expected):
    if type(raw) is not bytes or not 1 <= len(raw) <= 256 * 1024 or sha(raw) != expected:
        raise ValueError("HISTORICAL_MANIFEST_IDENTITY_MISMATCH")
    manifest = parse(raw)
    if type(manifest) is not dict or type(manifest.get("schema_version")) is not int:
        raise ValueError("HISTORICAL_MANIFEST_INVALID")
    if manifest["schema_version"] != 1:
        raise ValueError("HISTORICAL_MANIFEST_INVALID")
    return manifest


def inspect_spot_metadata(bundle, acquisition, *, bundle_sha256, acquisition_sha256):
    """Reconcile the native bundle and archived acquisition report before data access."""
    bundle = _pinned_manifest(bundle, bundle_sha256)
    acquisition = _pinned_manifest(acquisition, acquisition_sha256)
    try:
        if bundle["request"] != acquisition["request"]:
            raise ValueError
        request = history_request(bundle["request"])
        if request.symbol != "BTC/USDT":
            raise ValueError
        rows = (request.end - request.download_start) // timedelta(hours=1)
        if type(bundle["rows"]) is not int or bundle["rows"] != rows:
            raise ValueError
        if not all(_SHA.fullmatch(bundle[k]) for k in ("dataset_id", "parquet_sha256")):
            raise ValueError
        expected = {}
        month = request.download_start.replace(day=1, hour=0)
        while month < request.end:
            following = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
            url = _SOURCE + f"BTCUSDT-1h-{month:%Y-%m}.zip"
            expected[url] = (following - month) // timedelta(hours=1)
            month = following
        scans = {}
        for item in acquisition["sources"]:
            url = item["url"]
            if (
                url not in expected
                or url in scans
                or item["rows"] != expected[url]
                or item["expected_rows"] != expected[url]
                or item["missing"] != []
                or set(item["checks"]) != _CHECKS
                or any(result is not True for result in item["checks"].values())
                or not _SHA.fullmatch(item["sha256"])
                or not _SHA.fullmatch(item["csv_sha256"])
            ):
                raise ValueError
            scans[url] = item["sha256"]
        claimed = [(item["url"], item["sha256"]) for item in bundle["sources"]]
        if set(scans) != set(expected) or len(claimed) != len(scans) or dict(claimed) != scans:
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("HISTORICAL_PROVENANCE_OR_COVERAGE_INVALID") from None
    return {
        "request": request.model_dump(mode="json"),
        "coverage_start_utc": request.download_start.isoformat(),
        "coverage_end_utc": request.end.isoformat(),
        "dataset_id": bundle["dataset_id"],
        "parquet_sha256": bundle["parquet_sha256"],
        "bundle_manifest_sha256": bundle_sha256,
        "acquisition_manifest_sha256": acquisition_sha256,
        "rows_declared": rows,
        "source_count": len(scans),
        "evidence": "PINNED_ACQUISITION_METADATA_ONLY",
        "authorizes_execution": False,
    }


def verify_spot_snapshot(parquet, bundle, acquisition, *, approval):
    """Verify supplied captured bytes only. The caller must authorize and capture them."""
    if type(approval) is not HistoricalDataApproval:
        raise TypeError("HISTORICAL_DATA_APPROVAL_REQUIRED")
    approval = HistoricalDataApproval.model_validate(approval.model_dump())
    metadata = inspect_spot_metadata(
        bundle,
        acquisition,
        bundle_sha256=approval.bundle_manifest_sha256,
        acquisition_sha256=approval.acquisition_manifest_sha256,
    )
    approval.verify_metadata(metadata)
    if (
        type(parquet) is not bytes
        or not 1 <= len(parquet) <= 512 * 1024
        or sha(parquet) != metadata["parquet_sha256"]
    ):
        raise ValueError("HISTORICAL_PARQUET_IDENTITY_MISMATCH")
    file = pq.ParquetFile(BytesIO(parquet))
    footer = file.metadata
    if (
        footer.num_rows != metadata["rows_declared"]
        or footer.num_rows > 30000
        or footer.num_columns != 6
        or sum(footer.row_group(i).total_byte_size for i in range(footer.num_row_groups))
        > 8 * 1024 * 1024
    ):
        raise ValueError("HISTORICAL_PARQUET_LIMIT_OR_ROWS")
    frame = file.read().to_pandas()
    request = history_request(metadata["request"])
    validate_candles(frame, request)
    if fingerprint(frame, request) != metadata["dataset_id"]:
        raise ValueError("HISTORICAL_DATASET_FINGERPRINT_MISMATCH")
    return metadata | {"evidence": "VERIFIED_PINNED_SPOT_SNAPSHOT"}, frame
