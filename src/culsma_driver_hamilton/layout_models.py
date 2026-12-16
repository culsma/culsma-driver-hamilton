"""Native layout export snapshots; generation never establishes physical readiness."""
from dataclasses import dataclass
from .models import MethodArtifact


@dataclass(frozen=True)
class HamiltonNativeSection:
    name: str
    version: int
    fields: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class HamiltonLayoutPlacement:
    name: str
    model: str
    parent: str
    site: str
    x_mm: float
    y_mm: float
    z_mm: float
    definition: str
    positions: tuple[str, ...] = ()
    system_owned: bool = False
    angle_deg: int = 0


@dataclass(frozen=True)
class HamiltonLayoutExport:
    artifacts: tuple[MethodArtifact, ...]
    placements: tuple[HamiltonLayoutPlacement, ...]
    configuration_sha256: str
    vendor_validation: str = "not_performed"
    physical_execution_supported: bool = False


@dataclass(frozen=True)
class HamiltonLayoutModel:
    """Curated native definition identity, shared by editor and exporter."""
    model_id: str
    label: str
    definition: str
    category: str
    span: int = 0
    site_count: int = 0
    parents: tuple[str, ...] = ()
    geometry: tuple[int, int] | None = None
    position_ids: tuple[str, ...] = ()
    maximum_volume_uL: float | None = None
    validation_scope: str = "existing_native_definition"
    tip_capacity_uL: int | None = None
    labware_kind: str | None = None


@dataclass(frozen=True)
class HamiltonSystemLayoutProfile:
    """Declared native test profile; never inferred from a generic deck name."""
    profile_id: str = 'ml_star2_universal_waste_8pos_core96_v1'
    deck_model: str = 'STAR-54'
    native_deck: str = 'ML_STAR2.DCK'
    carrier_origin_mm: tuple[float, float, float] = (1364.5, 102, 100)
    carrier_id: str = 'culsma_waste_carrier'
    channel_waste_id: str = 'culsma_waste'
    core96_waste_id: str = 'culsma_core96_waste'


class HamiltonLayoutCatalogue:
    models = (
        HamiltonLayoutModel('Ariumlab_X_96PLT', 'Ariumlab Levitation X-96PLT', '', 'support'),
        HamiltonLayoutModel('Alpaqua_MagEx', 'Alpaqua Magnum Ex', r'Alpaqua\Alpaqua_MagEx.tml', 'support'),
        HamiltonLayoutModel('SMP_CAR_32_EPIL_A01_2.0mLTubes.rck', '32-position 2 mL microtube rack',
            r'UPMC\SMP_CAR_32_Blue_Adapters_Flip_Top_Tube\SMP_CAR_32_EPIL_A01_2.0mLTubes.rck',
            'labware', labware_kind='tube', position_ids=tuple(str(n) for n in range(1, 33)), maximum_volume_uL=2000),
        HamiltonLayoutModel('SMP_CAR_24_Falcon_15000ul.rck', '24-position 15 mL conical tube rack',
            r'Cell Assays\SMP_CAR_24_Falcon_15000ul.rck',
            'labware', labware_kind='tube', position_ids=tuple(str(n) for n in range(1, 25)), maximum_volume_uL=15000),
        HamiltonLayoutModel('SMP_CAR_32_EPIL_A00.rck', '32-position 1.5 mL microtube rack',
            r'ML_STAR\SMP_CAR_32_EPIL_A00.rck',
            'labware', labware_kind='tube', position_ids=tuple(str(n) for n in range(1, 33)), maximum_volume_uL=1500),
        HamiltonLayoutModel('Culsma_Corning_24_3400ul', 'Corning 24-well culture plate · 3.4 mL · custom definition',
            r'Culsma\Corning_24_3400ul.rck', 'labware', labware_kind='plate',
            parents=('CAR_5DWP', 'PLT_CAR_L5FLEX_MD_A00'), geometry=(4, 6), maximum_volume_uL=3400, validation_scope="custom_simulation_candidate"),
        HamiltonLayoutModel('CAR_HHS_3DWP', '4-site HHS / plate carrier · 7 tracks',
            r'Cell Assays\CAR_HHS_3DWP.tml', 'carrier', 7, 4),
        HamiltonLayoutModel('ABg_96_VB_DWP_2200ul', 'ABgene 96-position 2.2 mL deep-well plate',
            r'Cell Assays\ABg_96_VB_DWP_2200ul.rck', 'labware', labware_kind='plate',
            parents=('CAR_HHS_3DWP',), geometry=(8, 12), maximum_volume_uL=2200),
        HamiltonLayoutModel('CAR_5DWP', '5-site deep-well plate carrier · 6 tracks',
            r'Cell Assays\CAR_5DWP.tml', 'carrier', 6, 5),
        HamiltonLayoutModel('CAR_5TIP', '5-site tip carrier · 6 tracks',
            r'Cell Assays\CAR_5TIP.tml', 'carrier', 6, 5),
        HamiltonLayoutModel('RGT_CAR_5R60_A00', '5-site reagent carrier · 1 track',
            r'ML_STAR\Reagent\RGT_CAR_5R60_A00.tml', 'carrier', 1, 5),
        HamiltonLayoutModel('RGT_CAR_4R200_A00', '4-site reagent carrier · 2 tracks',
            r'ML_STAR\Reagent\RGT_CAR_4R200_A00.tml', 'carrier', 2, 4),
        HamiltonLayoutModel('TIP_CAR_288_HTF_C00', '3-site portrait tip carrier · 4 tracks',
            r'ML_STAR\TIP_CAR_288_HTF_C00.tml', 'carrier', 4, 3),
        HamiltonLayoutModel('TIP_CAR_288_HTF_B00', '3-site portrait tip carrier · 5 tracks',
            r'ML_STAR\TIP_CAR_288_HTF_B00.tml', 'carrier', 5, 3),
        HamiltonLayoutModel('PLT_CAR_L5FLEX_MD_A00', '5-site plate carrier · 7 tracks',
            r'ML_STAR\PLT_CAR_L5FLEX_MD_A00.tml', 'carrier', 7, 5),
        HamiltonLayoutModel('Ham_DW_Rgt_96_L', '96-position deep-well plate',
            r'Cell Assays\Ham_DW_Rgt_96_L.rck', 'labware', labware_kind='plate',
            parents=('CAR_5DWP', 'PLT_CAR_L5FLEX_MD_A00'), geometry=(8, 12)),
        HamiltonLayoutModel('TIP_50ulF_L.rck', '50 µL conductive filter tip rack',
            r'Culsma\ml_star_tip_50ulf_l_rck.rck', 'labware', labware_kind='tips',
            parents=('CAR_5TIP',), geometry=(8, 12), tip_capacity_uL=50),
        HamiltonLayoutModel('ST_L.rck', 'Standard 300 µL tip rack', r'ML_STAR\ST_L.rck',
            'labware', labware_kind='tips', parents=('CAR_5TIP',), geometry=(8, 12), tip_capacity_uL=300),
        HamiltonLayoutModel('STF_L.rck', 'Standard 300 µL filter tip rack', r'ML_STAR\STF_L.rck',
            'labware', labware_kind='tips', parents=('CAR_5TIP',), geometry=(8, 12), tip_capacity_uL=300),
        HamiltonLayoutModel('HTF_L', 'Filter tip rack', r'ML_STAR\HTF_L.rck',
            'labware', labware_kind='tips', parents=('CAR_5TIP',), geometry=(8, 12), tip_capacity_uL=1000),
        HamiltonLayoutModel('HTF_P', 'Filter tip rack · portrait', r'ML_STAR\htf_p.rck',
            'labware', labware_kind='tips', parents=('TIP_CAR_288_HTF_C00', 'TIP_CAR_288_HTF_B00'), geometry=(12, 8), tip_capacity_uL=1000),
        HamiltonLayoutModel('RGT_200ml_A00', '200 mL reagent reservoir · 8 positions',
            r'ML_STAR\Reagent\RGT_200ml_A00.rck', 'labware', labware_kind='reservoir',
            parents=('RGT_CAR_4R200_A00',), geometry=(8, 1), maximum_volume_uL=200000),
        HamiltonLayoutModel('RGT_CONT_60ML_BC_A00', '60 mL reagent vessel · 8 aspiration positions',
            r'ML_STAR\Reagent\rgt_cont_60ml_BC_A00.rck', 'labware', labware_kind='reservoir',
            parents=('RGT_CAR_5R60_A00',), position_ids=tuple(str(n) for n in range(1, 9)), maximum_volume_uL=60000),
    )
