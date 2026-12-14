"""Civil downlink kernel: independent bench values from THESIS_MULTIBAND_MODEL §5."""

import math

import pytest

from app.models.multiband import (
    ChannelSpec, EmissionSpec, FrequencyBand, ProfileSegment, ReceiverSpec, SpectrumSegment,
)
from app.models.coexistence import BANDS_MHZ
from app.services.coexistence import emission_segments, reference_scenario, run_study
from app.services.emission_spectrum import build_emission
from app.services.receiver_filter import build_response
from app.services.spectral_coupling import integrate_segments, sinr_db

MHZ = 1e6
BASE = 12e9
BAND = FrequencyBand(band_id="demo", low_hz=BASE, high_hz=BASE + 50 * MHZ)


def segment(low, high, attenuation=0):
    return ProfileSegment(offset_low_hz=low * MHZ, offset_high_hz=high * MHZ,
                          attenuation_db=attenuation)


def tx(center, width, power_mw, **options):
    channel = ChannelSpec(channel_id="downlink", band=BAND, center_hz=BASE + center * MHZ,
                          bandwidth_hz=width * MHZ)
    return EmissionSpec(emission_id="carrier", system_id="B", satellite_id="sat_b",
                        channel=channel, total_power_dbm=10 * math.log10(power_mw), **options)


def rx(center=1, width=2, **options):
    return ReceiverSpec(receiver_id="rx", station_id="station", center_hz=BASE + center * MHZ,
                        bandwidth_hz=width * MHZ, **options)


SKIRTS = (segment(-2, -1, 10), segment(-1, 1), segment(1, 2, 10))


@pytest.mark.parametrize("shoulders,skirts,expected", [
    (False, False, {}),
    (True, False, {("shoulder", "passband"): 1}),
    (False, True, {("main", "skirt"): 1.1}),
    (True, True, {("shoulder", "passband"): 1, ("main", "skirt"): 1}),
])
def test_factorial_bench(shoulders, skirts, expected):
    options = dict(shape="legacy_shoulders", shoulder_width_hz=MHZ,
                   shoulder_attenuation_db=10) if shoulders else {}
    source = build_emission(tx(3, 2, 22, **options))
    receiver = build_response(rx(response=SKIRTS) if skirts else rx())
    assert sum(s.psd_mw_hz * (s.high_hz - s.low_hz) for s in source) == pytest.approx(22, rel=1e-9)
    assert receiver.equivalent_bandwidth_hz == pytest.approx(2.2e6 if skirts else 2e6)
    rows = integrate_segments(source, receiver)
    assert len(rows) == len(expected)
    for row in rows:
        assert (row.emission_id, row.receiver_id) == ("carrier", "rx")
        assert row.high_hz - row.low_hz == MHZ
        assert row.power_mw == pytest.approx(expected[row.component, row.region], rel=1e-9)
    assert sum(r.power_mw for r in rows) == pytest.approx(sum(expected.values()), rel=1e-9, abs=0)


def test_asymmetric_emission_and_intersections():
    shape = (segment(-1, 1), segment(1, 2, 10), segment(2, 3, 20))
    source = build_emission(tx(1, 2, 21.1, shape="piecewise", segments=shape))
    rows = integrate_segments(source, build_response(rx(3.25, 1.5)))
    assert [s.power_mw for s in rows] == pytest.approx([0.5, 0.1], rel=1e-9)
    assert [(s.tx_segment_id, s.rx_segment_id) for s in rows] == [(1, 0), (2, 0)]
    assert rows[0].low_hz == BASE + 2.5e6
    assert rows[-1].high_hz == BASE + 4e6


def test_split_invariance_partial_overlap_and_wanted_power():
    receiver = build_response(rx(4, 2))
    for options in ({}, dict(shape="piecewise", segments=(segment(-2, 0), segment(0, 2)))):
        rows = integrate_segments(build_emission(tx(2, 4, 8, **options)), receiver)
        assert len(rows) == 1
        assert rows[0].high_hz - rows[0].low_hz == MHZ
        assert rows[0].power_mw == pytest.approx(2)
    wanted = build_emission(tx(1, 2, 4))
    assert integrate_segments(wanted, build_response(rx(2, 2)))[0].power_mw == pytest.approx(2)
    assert not integrate_segments(wanted, receiver)


def test_noise_power_response_normalization_and_sinr():
    ideal = build_response(rx())
    shifted = tuple(segment(lo, hi, db) for lo, hi, db in [(-2, -1, 13), (-1, 1, 3), (1, 2, 13)])
    shaped = build_response(rx(response=shifted))
    assert shaped.noise_dbm - ideal.noise_dbm == pytest.approx(0.41392685158, abs=1e-9)
    assert build_response(rx(25, 50)).noise_dbm == pytest.approx(-93.0102999566)
    assert sinr_db(10, 1, 1) == pytest.approx(6.98970004336)
    assert sinr_db(10, 0, 1) == pytest.approx(10)
    assert sinr_db(0, 0, 1) is None


def test_mhz_density_conversion_does_not_clip_faint_signals():
    spectrum = (SpectrumSegment.from_dbm_per_mhz("src", 0, "main", BASE, BASE + MHZ, -130),)
    assert 10 * math.log10(spectrum[0].psd_mw_hz) == pytest.approx(-190)
    row, = integrate_segments(spectrum, build_response(rx()))
    assert 10 * math.log10(row.power_mw) == pytest.approx(-130)


@pytest.mark.parametrize("invalid", [
    lambda: rx(width=0),
    lambda: rx(response=()),
    lambda: rx(response=(segment(-1, 0.5), segment(0, 1))),
    lambda: rx(response=(segment(0, 1), segment(-1, 0))),
    lambda: rx(response=(segment(-1, 1, 1e6),)),
    lambda: rx(noise_figure_db=float("nan")),
    lambda: segment(1, 1),
    lambda: segment(0, 1, -1),
    lambda: tx(0, 2, 1),
    lambda: tx(1, 2, 1, segments=SKIRTS),
    lambda: tx(1, 2, 1, shape="piecewise", segments=()),
    lambda: tx(1, 2, 1, shape="piecewise", segments=(segment(2, 3),)),
    lambda: tx(1, 2, 1, shape="legacy_shoulders", shoulder_width_hz=MHZ),
])
def test_invalid_configurations(invalid):
    with pytest.raises(ValueError):
        invalid()


def test_crossing_both_edges_and_json_roundtrip():
    # A single broad segment spans both nominal edges. Labels must change at
    # the edges without changing the energy or discarding out-of-band support.
    shape = (segment(-2, 2),)
    spec = tx(1, 2, 4, shape="piecewise", segments=shape)
    receiver = rx(response=shape)
    assert EmissionSpec.model_validate_json(spec.model_dump_json()) == spec
    assert ReceiverSpec.model_validate_json(receiver.model_dump_json()) == receiver
    source = build_emission(spec)
    assert source[0].low_hz < BAND.low_hz
    rows = integrate_segments(source, build_response(receiver))
    assert [(r.component, r.region) for r in rows] == [
        ("shoulder", "skirt"), ("main", "passband"), ("shoulder", "skirt"),
    ]
    assert [r.power_mw for r in rows] == pytest.approx([1, 2, 1])


def test_reject_invalid_inputs_before_accumulating_power():
    receiver = build_response(rx())
    source = build_emission(tx(1, 2, 4, shape="piecewise", segments=SKIRTS))
    with pytest.raises(ValueError):
        integrate_segments(source[::-1], receiver)
    with pytest.raises(ValueError):
        integrate_segments((source[0], source[0]), receiver)
    for values in [(-1, 0, 1), (0, -1, 1), (10, 1, 0), (1, math.inf, 1)]:
        with pytest.raises(ValueError):
            sinr_db(*values)


def _legacy_source(source):
    channel = source.channel
    low, high = BANDS_MHZ[channel.band]
    band = FrequencyBand(band_id=channel.band, low_hz=low * MHZ, high_hz=high * MHZ)
    return EmissionSpec(
        emission_id="source", system_id="demo", satellite_id="sat",
        channel=ChannelSpec(channel_id="channel", band=band, center_hz=channel.center_mhz * MHZ,
                            bandwidth_hz=channel.bandwidth_mhz * MHZ),
        total_power_dbm=source.power_dbm, shape="legacy_shoulders",
        shoulder_width_hz=source.shoulder_width_mhz * MHZ,
        shoulder_attenuation_db=source.shoulder_attenuation_db,
    )


@pytest.mark.parametrize("case,first_sinr", [
    ("reference", 12.17129995664), ("co_channel", 1.85607813173),
    ("adjacent", 12.16713792617), ("out_of_band", 12.14673724494),
])
def test_legacy_spectra_and_all_time_steps(case, first_sinr):
    """Check emission separately, then isolate filtering by sharing the propagated spectra."""
    scenario = reference_scenario(case)
    for source in (scenario.desired, scenario.other):
        if source is None:
            continue
        old = emission_segments(source)
        new = build_emission(_legacy_source(source))
        for expected, actual in zip(old, new, strict=True):
            assert (actual.low_hz, actual.high_hz) == (expected.low_mhz * MHZ, expected.high_mhz * MHZ)
            power = actual.psd_mw_hz * (actual.high_hz - actual.low_hz)
            assert power == pytest.approx(expected.power_mw, rel=1e-9, abs=0)

    samples = run_study(scenario)["samples"]
    assert len(samples) == 15
    assert samples[0]["sinr_db"] == pytest.approx(first_sinr, abs=1e-6)
    assert sum(s["signal_visible"] for s in samples) == 13
    assert sum(bool(s["contributions"]) for s in samples) == (0 if case == "reference" else 12)
    receiver = build_response(rx(0, 50))
    for sample in samples:
        spectra = {"system_a": [], "system_b": []}
        for idx, s in enumerate(sample["spectrum"]):
            spectra[s["source"]].append(SpectrumSegment.from_dbm_per_mhz(
                s["source"], idx, "main" if s["component"] == "in_band" else "shoulder",
                s["low_mhz"] * MHZ, s["high_mhz"] * MHZ, s["psd_dbm_per_mhz"],
            ))
        wanted = integrate_segments(spectra["system_a"], receiver)
        other = integrate_segments(spectra["system_b"], receiver)
        signal = sum(row.power_mw for row in wanted if row.component == "main")
        interference = sum(row.power_mw for row in other)
        assert receiver.noise_dbm == pytest.approx(sample["noise_dbm"], abs=1e-6)
        assert bool(signal) == sample["signal_visible"]
        for old_row, row in zip(sample["contributions"], other, strict=True):
            assert row.low_hz == old_row["low_mhz"] * MHZ
            assert row.high_hz == old_row["high_mhz"] * MHZ
            assert row.power_mw == pytest.approx(old_row["power_mw"], rel=1e-9, abs=0)
        if sample["interference_dbm"] is None:
            assert interference == 0
        else:
            assert 10 * math.log10(interference) == pytest.approx(sample["interference_dbm"], abs=1e-6)
        actual = sinr_db(signal, interference, 10 ** (receiver.noise_dbm / 10))
        if sample["sinr_db"] is None:
            assert actual is None
        else:
            assert actual == pytest.approx(sample["sinr_db"], abs=1e-6)
