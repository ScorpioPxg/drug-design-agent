"""
训练 ESM-2 + Morgan 指纹 DTI 融合模型

Phase 1: 下载 BindingDB 数据
Phase 2: 解析 + 去重蛋白序列 + 过滤
Phase 3: ESM-2 预计算去重后蛋白嵌入（~2小时）
Phase 4: 预计算 Morgan 指纹（~几分钟）
Phase 5: 训练 FusionDTI MLP（~15分钟）
Phase 6: 保存模型

用法:
    python scripts/train_esm2_dti.py
"""

import os
import sys
import json
import math
import pickle
import numpy as np
from pathlib import Path

import torch
import torch.nn as nn

# 项目根目录
ROOT = Path(__file__).parent.parent
DATA_DIR = ROOT / "data" / "bindingdb"
MODEL_DIR = ROOT / "models" / "esm2_dti"


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# FusionDTI 模型定义
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class FusionDTI(nn.Module):
    """ESM-2 蛋白嵌入 + Morgan 指纹 → 结合亲和力预测"""

    def __init__(self, protein_dim=1280, drug_dim=1024, hidden_dim=256):
        super().__init__()
        self.protein_proj = nn.Sequential(
            nn.Linear(protein_dim, hidden_dim),
            nn.ReLU(),
            nn.Dropout(0.1),
        )
        self.drug_proj = nn.Sequential(
            nn.Linear(drug_dim, hidden_dim),
            nn.ReLU(),
            nn.Dropout(0.1),
        )
        self.predictor = nn.Sequential(
            nn.Linear(hidden_dim * 2, 512),
            nn.ReLU(),
            nn.Dropout(0.1),
            nn.Linear(512, 128),
            nn.ReLU(),
            nn.Linear(128, 1),
        )

    def forward(self, protein_emb, drug_fp):
        p = self.protein_proj(protein_emb)
        d = self.drug_proj(drug_fp)
        x = torch.cat([p, d], dim=-1)
        return self.predictor(x).squeeze(-1)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Phase 1 + 2: 加载 Davis 数据集
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def load_davis_dataset():
    """加载 Davis 数据集（~30K 条蛋白-配体亲和力数据）"""
    from DeepPurpose.dataset import load_process_DAVIS
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        SMILES, Target_seq, y = load_process_DAVIS(
            path=str(DATA_DIR / "davis"), convert_to_log=True)

    from rdkit import Chem
    records = []
    skipped = 0
    for smi, seq, pkd in zip(SMILES, Target_seq, y):
        if len(seq) > 1022:
            skipped += 1
            continue
        mol = Chem.MolFromSmiles(smi)
        if mol is None:
            skipped += 1
            continue
        pkd = float(pkd)
        pkd = max(4.0, min(9.0, pkd))
        records.append({"smiles": smi, "sequence": seq, "pkd": pkd})

    print(f"Davis 数据集: {len(records)} 条有效记录, {skipped} 条跳过")
    return records


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Phase 3: ESM-2 预计算
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def precompute_esm2_embeddings(sequences, checkpoint_path=None):
    """预计算 ESM-2 蛋白嵌入（带 checkpoint 支持）"""
    sys.path.insert(0, str(ROOT / "scripts"))
    from esm2_protein_encoder import ESM2ProteinEncoder

    encoder = ESM2ProteinEncoder()

    # 检查 checkpoint
    start_idx = 0
    embeddings = {}
    if checkpoint_path and Path(checkpoint_path).exists():
        data = np.load(checkpoint_path, allow_pickle=True)
        embeddings = dict(zip(data["ids"], data["embeddings"]))
        start_idx = len(embeddings)
        print(f"从 checkpoint 恢复: {start_idx} 条已计算")

    # 去重
    unique_seqs = list(set(sequences) - set(embeddings.keys()))
    print(f"待计算: {len(unique_seqs)} 条独特序列")

    batch_size = 4
    for i in range(0, len(unique_seqs), batch_size):
        batch = unique_seqs[i:i + batch_size]
        embs = encoder.encode_batch(batch, batch_size=batch_size)
        for seq, emb in zip(batch, embs):
            embeddings[seq] = emb

        # 进度
        done = start_idx + i + len(batch)
        total = start_idx + len(unique_seqs)
        if (i + batch_size) % 100 == 0 or i + batch_size >= len(unique_seqs):
            print(f"  ESM-2 预计算: {done}/{total}")

        # 每 1000 条保存 checkpoint
        if checkpoint_path and (i + batch_size) % 1000 == 0:
            save_checkpoint(checkpoint_path, embeddings)

    # 最终保存
    if checkpoint_path:
        save_checkpoint(checkpoint_path, embeddings)

    return embeddings


def save_checkpoint(path, embeddings):
    """保存 checkpoint"""
    ids = list(embeddings.keys())
    embs = np.stack([embeddings[k] for k in ids])
    np.savez_compressed(path, ids=ids, embeddings=embs)
    print(f"  checkpoint 已保存: {len(ids)} 条")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Phase 4: Morgan 指纹
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def compute_morgan_fingerprints(smiles_list):
    """计算 Morgan 指纹"""
    from rdkit import Chem
    from rdkit.Chem import rdFingerprintGenerator

    fpg = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=1024)
    fps = []
    for smi in smiles_list:
        mol = Chem.MolFromSmiles(smi)
        if mol is None:
            fps.append(np.zeros(1024, dtype=np.float32))
        else:
            fps.append(np.array(fpg.GetFingerprintAsNumPy(mol), dtype=np.float32))
    return np.stack(fps)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Phase 5: 训练 MLP
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def train_fusion_model(protein_embs, drug_fps, pkd_values, epochs=50, batch_size=256):
    """训练融合 MLP"""
    device = "cuda" if torch.cuda.is_available() else "cpu"

    # 数据集划分
    n = len(pkd_values)
    indices = np.random.permutation(n)
    n_train = int(n * 0.9)
    train_idx = indices[:n_train]
    val_idx = indices[n_train:]

    # 转 tensor
    prot_train = torch.tensor(protein_embs[train_idx], dtype=torch.float32).to(device)
    drug_train = torch.tensor(drug_fps[train_idx], dtype=torch.float32).to(device)
    y_train = torch.tensor(pkd_values[train_idx], dtype=torch.float32).to(device)

    prot_val = torch.tensor(protein_embs[val_idx], dtype=torch.float32).to(device)
    drug_val = torch.tensor(drug_fps[val_idx], dtype=torch.float32).to(device)
    y_val = torch.tensor(pkd_values[val_idx], dtype=torch.float32).to(device)

    # 模型
    model = FusionDTI(protein_dim=protein_embs.shape[1], drug_dim=drug_fps.shape[1]).to(device)
    optimizer = torch.optim.Adam(model.parameters(), lr=1e-3, weight_decay=1e-5)
    scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(optimizer, patience=3, factor=0.5)
    loss_fn = nn.MSELoss()

    best_val_loss = float("inf")
    patience_counter = 0

    print(f"\n训练 FusionDTI: {n_train} train / {len(val_idx)} val")
    for epoch in range(epochs):
        model.train()
        train_loss = 0
        for i in range(0, n_train, batch_size):
            idx = slice(i, min(i + batch_size, n_train))
            pred = model(prot_train[idx], drug_train[idx])
            loss = loss_fn(pred, y_train[idx])
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()
            train_loss += loss.item() * (idx.stop - idx.start)
        train_loss /= n_train

        # 验证
        model.eval()
        with torch.no_grad():
            val_pred = model(prot_val, drug_val)
            val_loss = loss_fn(val_pred, y_val).item()

        scheduler.step(val_loss)

        if val_loss < best_val_loss:
            best_val_loss = val_loss
            best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}
            patience_counter = 0
        else:
            patience_counter += 1

        if (epoch + 1) % 5 == 0 or patience_counter == 0:
            print(f"  Epoch {epoch+1:3d}: train_loss={train_loss:.4f} val_loss={val_loss:.4f} "
                  f"{'(best)' if patience_counter == 0 else ''}")

        if patience_counter >= 10:
            print(f"  早停 @ epoch {epoch+1}")
            break

    model.load_state_dict(best_state)
    model.eval()
    print(f"最佳验证 loss: {best_val_loss:.4f}")
    return model


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 主流程
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def main():
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    # Phase 1 + 2: 加载 Davis 数据集
    processed_path = DATA_DIR / "processed_records.pkl"
    if processed_path.exists():
        print(f"加载已处理数据: {processed_path}")
        with open(processed_path, "rb") as f:
            records = pickle.load(f)
    else:
        records = load_davis_dataset()
        with open(processed_path, "wb") as f:
            pickle.dump(records, f)
        print(f"数据已保存: {processed_path}")

    sequences = [r["sequence"] for r in records]
    smiles_list = [r["smiles"] for r in records]
    pkd_values = np.array([r["pkd"] for r in records], dtype=np.float32)

    unique_seqs = set(sequences)
    print(f"\n数据统计: {len(records)} 条记录, {len(unique_seqs)} 个独特蛋白序列")

    # Phase 3: ESM-2 预计算
    emb_checkpoint = DATA_DIR / "esm2_embeddings.npz"
    embeddings_map = precompute_esm2_embeddings(sequences, str(emb_checkpoint))

    # 构建蛋白嵌入矩阵
    protein_embs = np.stack([embeddings_map[seq] for seq in sequences])
    print(f"蛋白嵌入矩阵: {protein_embs.shape}")

    # Phase 4: Morgan 指纹
    fp_path = DATA_DIR / "morgan_fps.npy"
    if fp_path.exists():
        print(f"加载已计算 Morgan 指纹: {fp_path}")
        drug_fps = np.load(fp_path)
    else:
        print("计算 Morgan 指纹...")
        drug_fps = compute_morgan_fingerprints(smiles_list)
        np.save(fp_path, drug_fps)
        print(f"Morgan 指纹已保存: {drug_fps.shape}")

    # Phase 5: 训练
    model = train_fusion_model(protein_embs, drug_fps, pkd_values)

    # Phase 6: 保存
    model_path = MODEL_DIR / "fusion_mlp.pt"
    torch.save(model.state_dict(), model_path)
    print(f"\n模型已保存: {model_path}")

    # 保存配置
    config = {
        "protein_dim": 1280,
        "drug_dim": 1024,
        "hidden_dim": 256,
        "normalize_offset": 4.0,
        "normalize_scale": 5.0,
        "model_type": "esm2_650m_morgan",
        "training_records": len(records),
        "unique_proteins": len(unique_seqs),
    }
    config_path = MODEL_DIR / "config.json"
    with open(config_path, "w") as f:
        json.dump(config, f, indent=2)
    print(f"配置已保存: {config_path}")


if __name__ == "__main__":
    main()
