"""论文分析结构化输出 Schema"""

from typing import Optional, List
from pydantic import BaseModel, Field, field_validator


class CompoundInfo(BaseModel):
    smiles: str = ""
    name: str = ""
    activity_type: str = ""  # IC50, Ki, Kd, EC50...
    activity_value: float = 0.0
    activity_unit: str = ""  # nM, uM, mM...
    molecular_weight: float = 0.0
    notes: str = ""

    @field_validator('activity_value', mode='before')
    @classmethod
    def parse_activity_value(cls, v):
        if v is None or v == "":
            return 0.0
        try:
            return float(v)
        except (ValueError, TypeError):
            return 0.0


class TargetInfo(BaseModel):
    name: str = ""
    uniprot_id: str = ""
    organism: str = ""
    binding_site: str = ""
    key_residues: List[str] = Field(default_factory=list)
    cofactor: str = ""


class SARRule(BaseModel):
    scaffold_smiles: str = ""
    modification: str = ""
    effect: str = ""  # "increase" or "decrease"
    magnitude: str = ""  # "strong", "moderate", "weak"
    target_property: str = ""  # potency, selectivity, solubility...


class MechanismInfo(BaseModel):
    inhibition_type: str = ""  # competitive, non-competitive, allosteric, irreversible...
    binding_mode: str = ""
    key_interactions: List[str] = Field(default_factory=list)


class ADMETInfo(BaseModel):
    solubility: str = ""
    permeability: str = ""
    metabolic_stability: str = ""
    toxicity_notes: str = ""
    bbb_penetration: str = ""


class MethodInfo(BaseModel):
    name: str = ""           # molecular_docking, md_simulation, etc.
    category: str = ""       # computational | experimental | both
    description: str = ""


class DiseaseInfo(BaseModel):
    name: str = ""
    mesh_id: str = ""
    disease_type: str = ""   # infectious | cancer | metabolic | autoimmune | ...
    description: str = ""


class DrugResistanceInfo(BaseModel):
    name: str = ""
    mutation_site: str = ""
    resistance_mechanism: str = ""
    description: str = ""


class PatentInfo(BaseModel):
    patent_number: str = ""
    title: str = ""
    assignee: str = ""
    filing_date: str = ""
    grant_date: str = ""


class PaperAnalysis(BaseModel):
    """单篇论文的完整分析结果"""
    paper_id: str = ""
    relevance_score: float = 0.0  # 0-10
    relevance_reason: str = ""
    target: TargetInfo = Field(default_factory=TargetInfo)
    compounds: List[CompoundInfo] = Field(default_factory=list)
    sar_rules: List[SARRule] = Field(default_factory=list)
    mechanism: MechanismInfo = Field(default_factory=MechanismInfo)
    methods: List[MethodInfo] = Field(default_factory=list)
    diseases: List[DiseaseInfo] = Field(default_factory=list)
    drug_resistances: List[DrugResistanceInfo] = Field(default_factory=list)
    patents: List[PatentInfo] = Field(default_factory=list)
    admet: ADMETInfo = Field(default_factory=ADMETInfo)
    summary: str = ""
