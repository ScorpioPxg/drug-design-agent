-- ============================================================
-- MolecularForge 论文知识图谱 Schema
-- 13 个实体表 + 12 个关系表 + FTS5 全文搜索
-- ============================================================

-- 1. 研究领域（层级分类）
CREATE TABLE IF NOT EXISTS research_fields (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    parent_id INTEGER,
    description TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (parent_id) REFERENCES research_fields(id)
);

-- 2. 论文（核心溯源节点）
CREATE TABLE IF NOT EXISTS papers (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    title TEXT NOT NULL,
    authors TEXT,
    year INTEGER,
    month INTEGER,
    published_at TEXT,
    abstract TEXT,
    doi TEXT,
    journal TEXT,
    url TEXT,
    citation_count INTEGER DEFAULT 0,
    keywords TEXT,
    research_field_id INTEGER,
    relevance_score REAL DEFAULT 0,
    UNIQUE(source, source_id),
    FOREIGN KEY (research_field_id) REFERENCES research_fields(id)
);

-- 3. 作者
CREATE TABLE IF NOT EXISTS authors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    normalized_name TEXT NOT NULL,
    affiliation TEXT,
    orcid TEXT,
    country TEXT,
    UNIQUE(normalized_name, affiliation)
);

-- 4. 化合物（核心药物节点）
CREATE TABLE IF NOT EXISTS compounds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_smiles TEXT,
    name TEXT,
    iupac_name TEXT,
    molecular_formula TEXT,
    molecular_weight REAL,
    logp REAL,
    tpsa REAL,
    hbd INTEGER,
    hba INTEGER,
    source_paper_id TEXT,
    discovery_year INTEGER,
    FOREIGN KEY (source_paper_id) REFERENCES papers(id)
);

-- 5. 靶点
CREATE TABLE IF NOT EXISTS targets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    normalized_name TEXT NOT NULL UNIQUE,
    uniprot_id TEXT,
    pdb_id TEXT,
    organism TEXT DEFAULT 'Homo sapiens',
    protein_family TEXT,
    binding_site_description TEXT,
    key_residues TEXT,
    cofactors TEXT
);

-- 6. 分子骨架
CREATE TABLE IF NOT EXISTS scaffolds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    smiles TEXT NOT NULL UNIQUE,
    name TEXT,
    scaffold_type TEXT,
    compound_count INTEGER DEFAULT 0
);

-- 7. SAR 规则
CREATE TABLE IF NOT EXISTS sar_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scaffold_smiles TEXT,
    modification TEXT NOT NULL,
    effect TEXT NOT NULL,
    magnitude TEXT,
    target_property TEXT,
    confidence REAL DEFAULT 0.5,
    evidence_count INTEGER DEFAULT 1,
    source_paper_id TEXT,
    FOREIGN KEY (source_paper_id) REFERENCES papers(id)
);

-- 8. 作用机制
CREATE TABLE IF NOT EXISTS mechanisms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mechanism_type TEXT NOT NULL,
    description TEXT,
    key_interactions TEXT,
    binding_mode TEXT
);

-- 9. 研究方法/技术
CREATE TABLE IF NOT EXISTS methods (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    category TEXT,
    description TEXT
);

-- 10. 活性数据（化合物-靶点关系实体）
CREATE TABLE IF NOT EXISTS activities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    compound_id INTEGER NOT NULL,
    target_id INTEGER NOT NULL,
    activity_type TEXT NOT NULL,
    activity_value REAL NOT NULL,
    activity_unit TEXT NOT NULL,
    activity_operator TEXT DEFAULT '=',
    assay_type TEXT,
    source_paper_id TEXT,
    confidence REAL DEFAULT 0.5,
    FOREIGN KEY (compound_id) REFERENCES compounds(id),
    FOREIGN KEY (target_id) REFERENCES targets(id),
    FOREIGN KEY (source_paper_id) REFERENCES papers(id)
);

-- 11. 疾病/适应症
CREATE TABLE IF NOT EXISTS diseases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    normalized_name TEXT NOT NULL UNIQUE,
    mesh_id TEXT,
    disease_type TEXT,
    description TEXT
);

-- 12. 耐药性
CREATE TABLE IF NOT EXISTS drug_resistances (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    mutation_site TEXT,
    resistance_mechanism TEXT,
    description TEXT,
    source_paper_id TEXT,
    FOREIGN KEY (source_paper_id) REFERENCES papers(id)
);

-- 13. 专利
CREATE TABLE IF NOT EXISTS patents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patent_number TEXT NOT NULL UNIQUE,
    title TEXT,
    assignee TEXT,
    filing_date TEXT,
    grant_date TEXT,
    url TEXT
);

-- ============================================================
-- 关系表
-- ============================================================

-- 论文-作者
CREATE TABLE IF NOT EXISTS paper_authors (
    paper_id TEXT NOT NULL,
    author_id INTEGER NOT NULL,
    author_order INTEGER,
    is_corresponding BOOLEAN DEFAULT 0,
    PRIMARY KEY (paper_id, author_id),
    FOREIGN KEY (paper_id) REFERENCES papers(id),
    FOREIGN KEY (author_id) REFERENCES authors(id)
);

-- 论文-靶点
CREATE TABLE IF NOT EXISTS paper_targets (
    paper_id TEXT NOT NULL,
    target_id INTEGER NOT NULL,
    relevance_in_paper TEXT,
    PRIMARY KEY (paper_id, target_id),
    FOREIGN KEY (paper_id) REFERENCES papers(id),
    FOREIGN KEY (target_id) REFERENCES targets(id)
);

-- 论文-化合物
CREATE TABLE IF NOT EXISTS paper_compounds (
    paper_id TEXT NOT NULL,
    compound_id INTEGER NOT NULL,
    role TEXT DEFAULT 'studied',
    PRIMARY KEY (paper_id, compound_id),
    FOREIGN KEY (paper_id) REFERENCES papers(id),
    FOREIGN KEY (compound_id) REFERENCES compounds(id)
);

-- 论文引用
CREATE TABLE IF NOT EXISTS paper_citations (
    citing_paper_id TEXT NOT NULL,
    cited_paper_id TEXT NOT NULL,
    PRIMARY KEY (citing_paper_id, cited_paper_id),
    FOREIGN KEY (citing_paper_id) REFERENCES papers(id),
    FOREIGN KEY (cited_paper_id) REFERENCES papers(id)
);

-- 论文-方法
CREATE TABLE IF NOT EXISTS paper_methods (
    paper_id TEXT NOT NULL,
    method_id INTEGER NOT NULL,
    role TEXT DEFAULT 'primary',
    PRIMARY KEY (paper_id, method_id),
    FOREIGN KEY (paper_id) REFERENCES papers(id),
    FOREIGN KEY (method_id) REFERENCES methods(id)
);

-- 化合物-骨架
CREATE TABLE IF NOT EXISTS compound_scaffolds (
    compound_id INTEGER NOT NULL,
    scaffold_id INTEGER NOT NULL,
    scaffold_level TEXT DEFAULT 'murcko',
    PRIMARY KEY (compound_id, scaffold_id),
    FOREIGN KEY (compound_id) REFERENCES compounds(id),
    FOREIGN KEY (scaffold_id) REFERENCES scaffolds(id)
);

-- 化合物相似性
CREATE TABLE IF NOT EXISTS compound_similarities (
    compound_a_id INTEGER NOT NULL,
    compound_b_id INTEGER NOT NULL,
    tanimoto REAL NOT NULL,
    fingerprint_type TEXT DEFAULT 'morgan',
    PRIMARY KEY (compound_a_id, compound_b_id),
    FOREIGN KEY (compound_a_id) REFERENCES compounds(id),
    FOREIGN KEY (compound_b_id) REFERENCES compounds(id)
);

-- 靶点关系
CREATE TABLE IF NOT EXISTS target_relationships (
    target_a_id INTEGER NOT NULL,
    target_b_id INTEGER NOT NULL,
    relationship_type TEXT NOT NULL,
    similarity REAL,
    PRIMARY KEY (target_a_id, target_b_id),
    FOREIGN KEY (target_a_id) REFERENCES targets(id),
    FOREIGN KEY (target_b_id) REFERENCES targets(id)
);

-- 靶点-疾病
CREATE TABLE IF NOT EXISTS target_diseases (
    target_id INTEGER NOT NULL,
    disease_id INTEGER NOT NULL,
    relationship_type TEXT DEFAULT 'associated',
    PRIMARY KEY (target_id, disease_id),
    FOREIGN KEY (target_id) REFERENCES targets(id),
    FOREIGN KEY (disease_id) REFERENCES diseases(id)
);

-- 化合物-疾病（适应症）
CREATE TABLE IF NOT EXISTS compound_diseases (
    compound_id INTEGER NOT NULL,
    disease_id INTEGER NOT NULL,
    indication_type TEXT DEFAULT 'primary',
    PRIMARY KEY (compound_id, disease_id),
    FOREIGN KEY (compound_id) REFERENCES compounds(id),
    FOREIGN KEY (disease_id) REFERENCES diseases(id)
);

-- 论文-疾病
CREATE TABLE IF NOT EXISTS paper_diseases (
    paper_id TEXT NOT NULL,
    disease_id INTEGER NOT NULL,
    PRIMARY KEY (paper_id, disease_id),
    FOREIGN KEY (paper_id) REFERENCES papers(id),
    FOREIGN KEY (disease_id) REFERENCES diseases(id)
);

-- 耐药性-靶点
CREATE TABLE IF NOT EXISTS resistance_targets (
    resistance_id INTEGER NOT NULL,
    target_id INTEGER NOT NULL,
    PRIMARY KEY (resistance_id, target_id),
    FOREIGN KEY (resistance_id) REFERENCES drug_resistances(id),
    FOREIGN KEY (target_id) REFERENCES targets(id)
);

-- 耐药性-化合物
CREATE TABLE IF NOT EXISTS resistance_compounds (
    resistance_id INTEGER NOT NULL,
    compound_id INTEGER NOT NULL,
    PRIMARY KEY (resistance_id, compound_id),
    FOREIGN KEY (resistance_id) REFERENCES drug_resistances(id),
    FOREIGN KEY (compound_id) REFERENCES compounds(id)
);

-- 论文-专利
CREATE TABLE IF NOT EXISTS paper_patents (
    paper_id TEXT NOT NULL,
    patent_id INTEGER NOT NULL,
    PRIMARY KEY (paper_id, patent_id),
    FOREIGN KEY (paper_id) REFERENCES papers(id),
    FOREIGN KEY (patent_id) REFERENCES patents(id)
);

-- 专利-化合物
CREATE TABLE IF NOT EXISTS patent_compounds (
    patent_id INTEGER NOT NULL,
    compound_id INTEGER NOT NULL,
    PRIMARY KEY (patent_id, compound_id),
    FOREIGN KEY (patent_id) REFERENCES patents(id),
    FOREIGN KEY (compound_id) REFERENCES compounds(id)
);

-- ============================================================
-- 索引
-- ============================================================

CREATE INDEX IF NOT EXISTS idx_papers_source ON papers(source, source_id);
CREATE INDEX IF NOT EXISTS idx_papers_year ON papers(year);
CREATE INDEX IF NOT EXISTS idx_papers_field ON papers(research_field_id);
-- 唯一索引：允许 NULL 值（SQLite 中 NULL 不违反 UNIQUE）
CREATE UNIQUE INDEX IF NOT EXISTS idx_compounds_smiles ON compounds(canonical_smiles) WHERE canonical_smiles IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_compounds_name ON compounds(LOWER(name)) WHERE name IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_targets_name ON targets(normalized_name);
CREATE INDEX IF NOT EXISTS idx_act_compound ON activities(compound_id);
CREATE INDEX IF NOT EXISTS idx_act_target ON activities(target_id);
CREATE INDEX IF NOT EXISTS idx_act_value ON activities(activity_type, activity_value);
CREATE INDEX IF NOT EXISTS idx_sar_paper ON sar_rules(source_paper_id);
CREATE INDEX IF NOT EXISTS idx_scaffold_smiles ON scaffolds(smiles);

-- ============================================================
-- FTS5 全文搜索
-- ============================================================

CREATE VIRTUAL TABLE IF NOT EXISTS papers_fts USING fts5(
    title, abstract, keywords,
    content=papers, content_rowid=rowid
);

-- FTS5 同步触发器
CREATE TRIGGER IF NOT EXISTS papers_ai AFTER INSERT ON papers BEGIN
    INSERT INTO papers_fts(rowid, title, abstract, keywords)
    VALUES (new.rowid, new.title, new.abstract, new.keywords);
END;

CREATE TRIGGER IF NOT EXISTS papers_ad AFTER DELETE ON papers BEGIN
    INSERT INTO papers_fts(papers_fts, rowid, title, abstract, keywords)
    VALUES ('delete', old.rowid, old.title, old.abstract, old.keywords);
END;

CREATE TRIGGER IF NOT EXISTS papers_au AFTER UPDATE ON papers BEGIN
    INSERT INTO papers_fts(papers_fts, rowid, title, abstract, keywords)
    VALUES ('delete', old.rowid, old.title, old.abstract, old.keywords);
    INSERT INTO papers_fts(rowid, title, abstract, keywords)
    VALUES (new.rowid, new.title, new.abstract, new.keywords);
END;
