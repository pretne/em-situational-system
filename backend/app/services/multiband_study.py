"""Reproducible offline civil coexistence studies using the multi-carrier engine."""

from datetime import timedelta
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.models.coexistence import BANDS_MHZ, CivilTransmitter, CoexistenceScenario
from app.models.multiband import (
    ChannelSpec, EmissionSpec, FrequencyBand, MultiBandScenario, MultiBandSnapshot,
    ReceiverSpec, ReceptionTask,
)
from app.models.schemas import GroundStationModel, SatelliteModel
from app.services.coexistence import EPOCH, reference_scenario
from app.services.multiband import MultiBandEngine, RX_GAIN_DBI, TX_GAIN_DBI
from app.services.orbit import OrbitEngine, generate_orbital_elements_constellation


class MultiBandStudy(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    model_version: Literal["civil-multiband-1"] = "civil-multiband-1"
    epoch: AwareDatetime = Field(strict=False)
    step_sec: int = Field(gt=0)
    steps: int = Field(gt=0)
    satellites: tuple[SatelliteModel, ...] = Field(strict=False)
    stations: tuple[GroundStationModel, ...] = Field(strict=False)
    scenario: MultiBandScenario

    @model_validator(mode="after")
    def check_references(self):
        self.scenario.validate_entities([s.id for s in self.satellites], [s.id for s in self.stations])
        return self


def civil_emission(key: str, source: CivilTransmitter) -> EmissionSpec:
    channel = source.channel
    low, high = BANDS_MHZ[channel.band]
    return EmissionSpec(
        emission_id=key, system_id=key, satellite_id=key,
        channel=ChannelSpec(
            channel_id=f"{key}_channel", center_hz=channel.center_mhz * 1e6,
            bandwidth_hz=channel.bandwidth_mhz * 1e6,
            band=FrequencyBand(band_id=channel.band, low_hz=low * 1e6, high_hz=high * 1e6),
        ),
        total_power_dbm=source.power_dbm, shape="legacy_shoulders",
        shoulder_width_hz=source.shoulder_width_mhz * 1e6,
        shoulder_attenuation_db=source.shoulder_attenuation_db,
    )


def from_legacy(scenario: CoexistenceScenario) -> MultiBandStudy:
    """Translate the original two-system benchmark without changing its API."""
    satellites = generate_orbital_elements_constellation([
        {"id": "system_a", "altitude_km": 550, "inclination_deg": 53},
        {"id": "system_b", "altitude_km": 600, "inclination_deg": 55, "raan_deg": 3},
    ], EPOCH)
    station = GroundStationModel(
        id="rx_a", name="合成接收站 A", latitude=scenario.receiver_latitude_deg,
        longitude=scenario.receiver_longitude_deg, visible_elevation_deg=10,
    )
    desired = civil_emission("system_a", scenario.desired)
    sources = [desired]
    if scenario.other is not None:
        sources.append(civil_emission("system_b", scenario.other))
    receiver = ReceiverSpec(
        receiver_id="rx_a", station_id=station.id, center_hz=desired.channel.center_hz,
        bandwidth_hz=desired.channel.bandwidth_hz,
    )
    task = ReceptionTask(link_id="system_a_rx_a", receiver_id=receiver.receiver_id,
                         desired_emission_id=desired.emission_id)
    return MultiBandStudy(
        epoch=EPOCH, steps=scenario.steps, step_sec=scenario.step_sec,
        satellites=tuple(satellites), stations=(station,),
        scenario=MultiBandScenario(emissions=tuple(sources), receivers=(receiver,), tasks=(task,)),
    )


def run_multiband_study(study: MultiBandStudy) -> list[MultiBandSnapshot]:
    orbit = OrbitEngine(list(study.satellites), list(study.stations), epoch=study.epoch)
    engine = MultiBandEngine(study.scenario)
    samples = []
    for index in range(study.steps):
        when = study.epoch + timedelta(seconds=index * study.step_sec)
        samples.extend(engine.at(orbit, when).values())
    return samples


def demo_study() -> MultiBandStudy:
    """A receives its wanted link, B contributes across windows and C within the lower window."""
    base = from_legacy(reference_scenario("out_of_band"))
    third = civil_emission("system_c", reference_scenario("adjacent").other)
    extra = generate_orbital_elements_constellation([
        {"id": "system_c", "altitude_km": 580, "inclination_deg": 54, "raan_deg": 1},
    ], base.epoch)
    return MultiBandStudy(
        epoch=base.epoch, step_sec=base.step_sec, steps=base.steps,
        satellites=base.satellites + tuple(extra), stations=base.stations,
        scenario=MultiBandScenario(emissions=base.scenario.emissions + (third,),
                                   receivers=base.scenario.receivers, tasks=base.scenario.tasks),
    )


def bundle(study: MultiBandStudy) -> dict:
    samples = run_multiband_study(study)
    return {
        "study": study.model_dump(mode="json"),
        "assumptions": {"tx_gain_dbi": TX_GAIN_DBI, "rx_gain_dbi": RX_GAIN_DBI,
                        "doppler_shift_applied": False, "loss_sampling": "segment_midpoint"},
        "samples": [s.model_dump(mode="json") for s in samples],
    }
