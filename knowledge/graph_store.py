"""论文知识图谱存储层 —— SQLite + FTS5

提供图谱的 CRUD 操作、增量去重、SMILES 标准化、骨架分解。
"""

import json
import os
import sqlite3
from pathlib import Path
from typing import List, Optional, Dict, Any

DB_PATH = Path(__file__).parent.parent / "data" / "db" / "kb.sqlite"
SCHEMA_PATH = Path(__file__).parent / "schema.sql"


# ===================== 连接管理 =====================

def get_conn() -> sqlite3.Connection:
    os.makedirs(DB_PATH.parent, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    """初始化图谱 schema，如果旧表结构不兼容则重建"""
    conn = get_conn()

    # 检查 papers 表是否有 source_id 列（新 schema 的标志）
    try:
        cols = [row[1] for row in conn.execute("PRAGMA table_info(papers)").fetchall()]
        if "source_id" not in cols:
            # 旧 schema，删除所有表重建
            _drop_all(conn)
    except Exception:
        pass

    with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
        conn.executescript(f.read())
    conn.commit()
    conn.close()


def _drop_all(conn):
    """删除所有图谱表（用于 schema 迁移）"""
    tables = [
        "compound_similarities", "compound_scaffolds", "paper_citations",
        "paper_compounds", "paper_targets", "paper_authors", "paper_methods",
        "target_diseases", "compound_diseases", "paper_diseases",
        "resistance_targets", "resistance_compounds",
        "paper_patents", "patent_compounds",
        "activities", "sar_rules", "mechanisms", "methods", "scaffolds",
        "compounds", "targets", "authors", "papers", "research_fields",
        "diseases", "drug_resistances", "patents",
        "papers_fts",
    ]
    for t in tables:
        try:
            conn.execute(f"DROP TABLE IF EXISTS {t}")
        except Exception:
            pass
    conn.commit()


# ===================== RDKit 工具 =====================

def canonicalize_smiles(smiles: str) -> str:
    """RDKit 标准化 SMILES，失败返回原值"""
    if not smiles:
        return smiles
    try:
        from rdkit import Chem
        mol = Chem.MolFromSmiles(str(smiles))
        if mol:
            return Chem.MolToSmiles(mol)
    except (ImportError, Exception):
        pass
    return smiles


def compute_murcko_scaffold(smiles: str) -> Optional[str]:
    """RDKit Murcko 骨架分解，返回骨架 SMILES"""
    if not smiles:
        return None
    try:
        from rdkit import Chem
        from rdkit.Chem.Scaffolds.MurckoScaffold import GetScaffoldForMol
        mol = Chem.MolFromSmiles(str(smiles))
        if mol:
            scaffold = GetScaffoldForMol(mol)
            return Chem.MolToSmiles(scaffold)
    except (ImportError, Exception):
        pass
    return None


def compute_molecular_props(smiles: str) -> dict:
    """RDKit 计算分子性质"""
    if not smiles:
        return {}
    try:
        from rdkit import Chem
        from rdkit.Chem import Descriptors, QED, Crippen, Lipinski
        mol = Chem.MolFromSmiles(str(smiles))
        if mol:
            return {
                "molecular_formula": Chem.rdMolDescriptors.CalcMolFormula(mol),
                "molecular_weight": round(Descriptors.MolWt(mol), 2),
                "logp": round(Crippen.MolLogP(mol), 2),
                "tpsa": round(Descriptors.TPSA(mol), 2),
                "hbd": Lipinski.NumHDonors(mol),
                "hba": Lipinski.NumHAcceptors(mol),
            }
    except (ImportError, Exception):
        pass
    return {}


def compute_tanimoto(smiles_a: str, smiles_b: str) -> float:
    """计算两个分子的 Tanimoto 相似度（Morgan 指纹）"""
    if not smiles_a or not smiles_b:
        return 0.0
    try:
        from rdkit import Chem
        from rdkit.Chem import AllChem, DataStructs
        mol_a = Chem.MolFromSmiles(str(smiles_a))
        mol_b = Chem.MolFromSmiles(str(smiles_b))
        if mol_a and mol_b:
            fp_a = AllChem.GetMorganFingerprintAsBitVect(mol_a, 2)
            fp_b = AllChem.GetMorganFingerprintAsBitVect(mol_b, 2)
            return round(DataStructs.TanimotoSimilarity(fp_a, fp_b), 4)
    except (ImportError, Exception):
        pass
    return 0.0


# ===================== 写入操作 =====================

def save_research_field(name: str, description: str = "", parent_id: int = None) -> int:
    """保存研究领域，返回 ID"""
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO research_fields (name, description, parent_id) VALUES (?, ?, ?)",
        (name, description, parent_id)
    )
    row = conn.execute("SELECT id FROM research_fields WHERE name = ?", (name,)).fetchone()
    conn.commit()
    conn.close()
    return row["id"]


def save_paper(paper: dict, research_field_id: int = None) -> str:
    """保存论文（增量去重），返回 paper ID"""
    conn = get_conn()
    paper_id = paper.get("id", f"{paper.get('source', 'unknown')}:{paper.get('source_id', '')}")
    conn.execute("""
        INSERT OR IGNORE INTO papers
        (id, source, source_id, title, authors, year, month, published_at,
         abstract, doi, journal, url, citation_count, keywords, research_field_id, relevance_score)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        paper_id,
        paper.get("source", ""),
        paper.get("source_id", ""),
        paper.get("title", ""),
        json.dumps(paper.get("authors", []), ensure_ascii=False),
        paper.get("year"),
        paper.get("month"),
        paper.get("published_at", ""),
        paper.get("abstract", ""),
        paper.get("doi", ""),
        paper.get("journal", ""),
        paper.get("url", ""),
        paper.get("citation_count", 0),
        json.dumps(paper.get("keywords", []), ensure_ascii=False),
        research_field_id,
        paper.get("relevance_score", 0),
    ))
    conn.commit()
    conn.close()
    return paper_id


def save_papers_batch(papers: List[dict], research_field_id: int = None) -> int:
    """批量保存论文，返回实际新增数量"""
    count = 0
    for p in papers:
        save_paper(p, research_field_id)
        count += 1
    return count


def get_existing_paper_ids() -> set:
    """返回知识图谱中已存在的所有 paper id 集合（用于 search_papers 加 in_graph 标志）"""
    conn = get_conn()
    try:
        rows = conn.execute("SELECT id FROM papers").fetchall()
        return {r["id"] for r in rows if r["id"]}
    finally:
        conn.close()


def save_target(target: dict) -> int:
    """保存靶点（增量去重），返回 target ID"""
    conn = get_conn()
    norm_name = target.get("name", "").strip().lower()
    if not norm_name:
        conn.close()
        return 0
    conn.execute("""
        INSERT OR IGNORE INTO targets
        (name, normalized_name, uniprot_id, pdb_id, organism, protein_family,
         binding_site_description, key_residues, cofactors)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        target.get("name", ""),
        norm_name,
        target.get("uniprot_id", ""),
        target.get("pdb_id", ""),
        target.get("organism", "Homo sapiens"),
        target.get("protein_family", ""),
        target.get("binding_site_description", ""),
        json.dumps(target.get("key_residues", []), ensure_ascii=False),
        json.dumps(target.get("cofactors", []), ensure_ascii=False),
    ))
    row = conn.execute("SELECT id FROM targets WHERE normalized_name = ?", (norm_name,)).fetchone()
    conn.commit()
    conn.close()
    return row["id"]


def save_compound(compound: dict, source_paper_id: str = None) -> int:
    """保存化合物（基于 canonical SMILES 或名称去重），返回 compound ID"""
    smiles = compound.get("smiles", "")
    name = compound.get("name", "")

    if not smiles and not name:
        return 0

    # 如果有 SMILES，用 canonical SMILES 去重；否则用名称去重
    if smiles:
        canonical = canonicalize_smiles(smiles)
        props = compute_molecular_props(canonical)
    else:
        canonical = None  # 用 NULL 而非空字符串，避免 UNIQUE 约束冲突
        props = {}

    conn = get_conn()

    # 检查是否已存在（按 SMILES 或名称去重）
    existing = None
    if canonical:
        existing = conn.execute("SELECT id FROM compounds WHERE canonical_smiles = ?", (canonical,)).fetchone()
    if not existing and name:
        norm_name = name.strip().lower()
        existing = conn.execute("SELECT id FROM compounds WHERE name IS NOT NULL AND LOWER(name) = ?", (norm_name,)).fetchone()

    if existing:
        compound_id = existing["id"]
        # 关联新论文
        if source_paper_id:
            conn.execute(
                "INSERT OR IGNORE INTO paper_compounds (paper_id, compound_id, role) VALUES (?, ?, ?)",
                (source_paper_id, compound_id, "studied")
            )
        conn.commit()
        conn.close()
        return compound_id

    # 插入新化合物
    conn.execute("""
        INSERT INTO compounds
        (canonical_smiles, name, iupac_name, molecular_formula,
         molecular_weight, logp, tpsa, hbd, hba, source_paper_id, discovery_year)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        canonical,
        name,
        compound.get("iupac_name", ""),
        props.get("molecular_formula", ""),
        props.get("molecular_weight", 0),
        props.get("logp", 0),
        props.get("tpsa", 0),
        props.get("hbd", 0),
        props.get("hba", 0),
        source_paper_id,
        compound.get("discovery_year"),
    ))

    # 查找刚插入的化合物
    if canonical:
        row = conn.execute("SELECT id FROM compounds WHERE canonical_smiles = ?", (canonical,)).fetchone()
    else:
        row = conn.execute("SELECT id FROM compounds WHERE name = ? ORDER BY id DESC LIMIT 1", (name,)).fetchone()
    compound_id = row["id"]

    # 如果提供了论文，建立关联
    if source_paper_id:
        conn.execute(
            "INSERT OR IGNORE INTO paper_compounds (paper_id, compound_id, role) VALUES (?, ?, ?)",
            (source_paper_id, compound_id, "studied")
        )

    conn.commit()
    conn.close()

    # 自动提取骨架
    _ensure_scaffold(canonical, compound_id)

    return compound_id


def _ensure_scaffold(canonical_smiles: str, compound_id: int):
    """自动提取并关联骨架"""
    scaffold_smiles = compute_murcko_scaffold(canonical_smiles)
    if not scaffold_smiles or scaffold_smiles == canonical_smiles:
        return

    conn = get_conn()
    conn.execute("INSERT OR IGNORE INTO scaffolds (smiles, scaffold_type) VALUES (?, 'murcko')", (scaffold_smiles,))
    row = conn.execute("SELECT id FROM scaffolds WHERE smiles = ?", (scaffold_smiles,)).fetchone()
    scaffold_id = row["id"]

    conn.execute(
        "INSERT OR IGNORE INTO compound_scaffolds (compound_id, scaffold_id, scaffold_level) VALUES (?, ?, 'murcko')",
        (compound_id, scaffold_id)
    )
    conn.execute("UPDATE scaffolds SET compound_count = (SELECT COUNT(*) FROM compound_scaffolds WHERE scaffold_id = ?) WHERE id = ?", (scaffold_id, scaffold_id))
    conn.commit()
    conn.close()


def save_activity(activity: dict) -> int:
    """保存活性数据，返回 activity ID"""
    conn = get_conn()
    conn.execute("""
        INSERT INTO activities
        (compound_id, target_id, activity_type, activity_value, activity_unit,
         activity_operator, assay_type, source_paper_id, confidence)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        activity.get("compound_id"),
        activity.get("target_id"),
        activity.get("activity_type", ""),
        activity.get("activity_value", 0),
        activity.get("activity_unit", ""),
        activity.get("activity_operator", "="),
        activity.get("assay_type", ""),
        activity.get("source_paper_id"),
        activity.get("confidence", 0.5),
    ))
    conn.commit()
    rowid = conn.execute("SELECT last_insert_rowid() as id").fetchone()["id"]
    conn.close()
    return rowid


def save_sar_rule(sar: dict, source_paper_id: str = None) -> int:
    """保存 SAR 规则"""
    conn = get_conn()
    conn.execute("""
        INSERT INTO sar_rules
        (scaffold_smiles, modification, effect, magnitude, target_property,
         confidence, evidence_count, source_paper_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        sar.get("scaffold_smiles", ""),
        sar.get("modification", ""),
        sar.get("effect", ""),
        sar.get("magnitude", ""),
        sar.get("target_property", ""),
        sar.get("confidence", 0.5),
        sar.get("evidence_count", 1),
        source_paper_id,
    ))
    conn.commit()
    rowid = conn.execute("SELECT last_insert_rowid() as id").fetchone()["id"]
    conn.close()
    return rowid


def save_mechanism(mechanism: dict) -> int:
    """保存作用机制"""
    conn = get_conn()
    conn.execute("""
        INSERT INTO mechanisms (mechanism_type, description, key_interactions, binding_mode)
        VALUES (?, ?, ?, ?)
    """, (
        mechanism.get("mechanism_type", ""),
        mechanism.get("description", ""),
        json.dumps(mechanism.get("key_interactions", []), ensure_ascii=False),
        mechanism.get("binding_mode", ""),
    ))
    conn.commit()
    rowid = conn.execute("SELECT last_insert_rowid() as id").fetchone()["id"]
    conn.close()
    return rowid


def save_method(name: str, category: str = "", description: str = "") -> int:
    """保存研究方法（增量去重），返回 method ID"""
    conn = get_conn()
    conn.execute("""
        INSERT OR IGNORE INTO methods (name, category, description) VALUES (?, ?, ?)
    """, (name, category, description))
    row = conn.execute("SELECT id FROM methods WHERE name = ?", (name,)).fetchone()
    conn.commit()
    conn.close()
    return row["id"] if row else 0


def link_paper_method(paper_id: str, method_id: int, role: str = "primary"):
    """建立论文-方法关系"""
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO paper_methods (paper_id, method_id, role) VALUES (?, ?, ?)",
        (paper_id, method_id, role)
    )
    conn.commit()
    conn.close()


def link_paper_target(paper_id: str, target_id: int, relevance: str = "primary"):
    """建立论文-靶点关系"""
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO paper_targets (paper_id, target_id, relevance_in_paper) VALUES (?, ?, ?)",
        (paper_id, target_id, relevance)
    )
    conn.commit()
    conn.close()


def link_paper_author(paper_id: str, author_id: int, order: int = 0, corresponding: bool = False):
    """建立论文-作者关系"""
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO paper_authors (paper_id, author_id, author_order, is_corresponding) VALUES (?, ?, ?, ?)",
        (paper_id, author_id, order, corresponding)
    )
    conn.commit()
    conn.close()


def save_author(name: str, affiliation: str = "", orcid: str = "", country: str = "") -> int:
    """保存作者（增量去重），返回 author ID"""
    conn = get_conn()
    norm = name.strip().lower()
    conn.execute("""
        INSERT OR IGNORE INTO authors (name, normalized_name, affiliation, orcid, country)
        VALUES (?, ?, ?, ?, ?)
    """, (name, norm, affiliation, orcid, country))
    row = conn.execute("SELECT id FROM authors WHERE normalized_name = ? AND (affiliation = ? OR (affiliation IS NULL AND ? IS NULL))",
                       (norm, affiliation, affiliation)).fetchone()
    conn.commit()
    conn.close()
    return row["id"] if row else 0


def save_disease(disease: dict) -> int:
    """保存疾病（增量去重），返回 disease ID"""
    conn = get_conn()
    norm_name = disease.get("name", "").strip().lower()
    if not norm_name:
        conn.close()
        return 0
    conn.execute("""
        INSERT OR IGNORE INTO diseases (name, normalized_name, mesh_id, disease_type, description)
        VALUES (?, ?, ?, ?, ?)
    """, (
        disease.get("name", ""),
        norm_name,
        disease.get("mesh_id", ""),
        disease.get("disease_type", ""),
        disease.get("description", ""),
    ))
    row = conn.execute("SELECT id FROM diseases WHERE normalized_name = ?", (norm_name,)).fetchone()
    conn.commit()
    conn.close()
    return row["id"] if row else 0


def link_target_disease(target_id: int, disease_id: int, relationship_type: str = "associated"):
    """建立靶点-疾病关系"""
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO target_diseases (target_id, disease_id, relationship_type) VALUES (?, ?, ?)",
        (target_id, disease_id, relationship_type)
    )
    conn.commit()
    conn.close()


def link_compound_disease(compound_id: int, disease_id: int, indication_type: str = "primary"):
    """建立化合物-疾病关系（适应症）"""
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO compound_diseases (compound_id, disease_id, indication_type) VALUES (?, ?, ?)",
        (compound_id, disease_id, indication_type)
    )
    conn.commit()
    conn.close()


def link_paper_disease(paper_id: str, disease_id: int):
    """建立论文-疾病关系"""
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO paper_diseases (paper_id, disease_id) VALUES (?, ?)",
        (paper_id, disease_id)
    )
    conn.commit()
    conn.close()


def save_drug_resistance(resistance: dict, source_paper_id: str = None) -> int:
    """保存耐药性信息，返回 resistance ID"""
    conn = get_conn()
    conn.execute("""
        INSERT INTO drug_resistances (name, mutation_site, resistance_mechanism, description, source_paper_id)
        VALUES (?, ?, ?, ?, ?)
    """, (
        resistance.get("name", ""),
        resistance.get("mutation_site", ""),
        resistance.get("resistance_mechanism", ""),
        resistance.get("description", ""),
        source_paper_id,
    ))
    conn.commit()
    rowid = conn.execute("SELECT last_insert_rowid() as id").fetchone()["id"]
    conn.close()
    return rowid


def link_resistance_target(resistance_id: int, target_id: int):
    """建立耐药性-靶点关系"""
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO resistance_targets (resistance_id, target_id) VALUES (?, ?)",
        (resistance_id, target_id)
    )
    conn.commit()
    conn.close()


def link_resistance_compound(resistance_id: int, compound_id: int):
    """建立耐药性-化合物关系"""
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO resistance_compounds (resistance_id, compound_id) VALUES (?, ?)",
        (resistance_id, compound_id)
    )
    conn.commit()
    conn.close()


def save_patent(patent: dict) -> int:
    """保存专利（增量去重），返回 patent ID"""
    conn = get_conn()
    patent_number = patent.get("patent_number", "")
    if not patent_number:
        conn.close()
        return 0
    conn.execute("""
        INSERT OR IGNORE INTO patents (patent_number, title, assignee, filing_date, grant_date, url)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (
        patent_number,
        patent.get("title", ""),
        patent.get("assignee", ""),
        patent.get("filing_date", ""),
        patent.get("grant_date", ""),
        patent.get("url", ""),
    ))
    row = conn.execute("SELECT id FROM patents WHERE patent_number = ?", (patent_number,)).fetchone()
    conn.commit()
    conn.close()
    return row["id"] if row else 0


def link_paper_patent(paper_id: str, patent_id: int):
    """建立论文-专利关系"""
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO paper_patents (paper_id, patent_id) VALUES (?, ?)",
        (paper_id, patent_id)
    )
    conn.commit()
    conn.close()


def link_patent_compound(patent_id: int, compound_id: int):
    """建立专利-化合物关系"""
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO patent_compounds (patent_id, compound_id) VALUES (?, ?)",
        (patent_id, compound_id)
    )
    conn.commit()
    conn.close()


def compute_compound_similarities(compound_id: int, smiles: str, threshold: float = 0.7):
    """计算新化合物与已有化合物的相似度"""
    conn = get_conn()
    existing = conn.execute("SELECT id, canonical_smiles FROM compounds WHERE id != ?", (compound_id,)).fetchall()
    for row in existing:
        sim = compute_tanimoto(smiles, row["canonical_smiles"])
        if sim >= threshold:
            a, b = min(compound_id, row["id"]), max(compound_id, row["id"])
            conn.execute("""
                INSERT OR REPLACE INTO compound_similarities
                (compound_a_id, compound_b_id, tanimoto, fingerprint_type) VALUES (?, ?, ?, 'morgan')
            """, (a, b, sim))
    conn.commit()
    conn.close()


# ===================== 统计查询 =====================

def get_stats() -> dict:
    """获取图谱统计信息"""
    conn = get_conn()
    stats = {}
    for table in ["papers", "compounds", "targets", "scaffolds", "activities",
                   "authors", "sar_rules", "mechanisms", "methods", "research_fields",
                   "diseases", "drug_resistances", "patents"]:
        try:
            row = conn.execute(f"SELECT COUNT(*) as cnt FROM {table}").fetchone()
            stats[table] = row["cnt"]
        except:
            stats[table] = 0
    # 关系统计
    for table in ["paper_authors", "paper_targets", "paper_compounds",
                   "compound_scaffolds", "compound_similarities", "paper_methods",
                   "target_diseases", "compound_diseases", "paper_diseases",
                   "resistance_targets", "resistance_compounds",
                   "paper_patents", "patent_compounds"]:
        try:
            row = conn.execute(f"SELECT COUNT(*) as cnt FROM {table}").fetchone()
            stats[table] = row["cnt"]
        except:
            stats[table] = 0
    conn.close()
    return stats
