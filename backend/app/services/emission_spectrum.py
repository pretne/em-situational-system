"""Power-conserving, piecewise constant civilian communication spectra."""

import math

from app.models.multiband import EmissionSpec, ProfileSegment, SpectrumSegment, profile_parts, rectangle


def _profile(spec: EmissionSpec) -> tuple[ProfileSegment, ...]:
    if spec.shape == "piecewise":
        return spec.segments
    main = rectangle(spec.channel.bandwidth_hz)
    width = spec.shoulder_width_hz
    if not width:
        return (main,)
    half = main.offset_high_hz
    return (
        ProfileSegment(offset_low_hz=-half - width, offset_high_hz=-half,
                       attenuation_db=spec.shoulder_attenuation_db),
        main,
        ProfileSegment(offset_low_hz=half, offset_high_hz=half + width,
                       attenuation_db=spec.shoulder_attenuation_db),
    )


def build_emission(spec: EmissionSpec) -> tuple[SpectrumSegment, ...]:
    """Normalize over the full emission before applying path losses or receiver filtering."""
    parts = list(profile_parts(spec.channel, _profile(spec)))
    weights = [10 ** (-db / 10) for _, _, _, db in parts]
    area = math.fsum((b - a) * weight for (a, b, _, _), weight in zip(parts, weights))
    if not 0 < area < math.inf:
        raise ValueError("invalid integrated spectral weight")
    try:
        power_mw = 10 ** (spec.total_power_dbm / 10)
    except OverflowError as exc:
        raise ValueError("total power outside representable range") from exc
    return tuple(
        SpectrumSegment(emission_id=spec.emission_id, segment_id=i,
                        component="main" if main else "shoulder",
                        low_hz=a, high_hz=b, psd_mw_hz=power_mw * (weights[i] / area))
        for i, (a, b, main, _) in enumerate(parts)
    )
