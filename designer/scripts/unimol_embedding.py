"""
用Uni-Mol预训练权重直接提取分子嵌入向量
无需微调，encoder冻结 → 512维嵌入 → sklearn分类器

用法:
    extractor = UniMolEmbedding(model_path="...")
    embeddings = extractor.extract(smiles_list)
"""

import pickle
import numpy as np
from pathlib import Path
from rdkit import Chem
from rdkit.Chem import AllChem

import torch
import torch.nn as nn
from unimol_tools.data import Dictionary
from unimol_tools.data.conformer import inner_smi2coords
from unimol_tools.pretrain.unimol import UniMolModel
from unimol_tools.utils.config_handler import YamlHandler


class UniMolEmbedding:
    """Uni-Mol分子嵌入提取器"""

    def __init__(self,
                 weights_path: str,
                 dict_path: str,
                 config_path: str = None,
                 device: str = "cuda"):
        self.device = device if torch.cuda.is_available() else "cpu"

        # 加载词典
        self.dictionary = Dictionary.load(dict_path)
        self.padding_idx = self.dictionary.pad()

        # 加载配置
        if config_path is None:
            # 使用默认配置
            from omegaconf import OmegaConf
            config = OmegaConf.create({
                "encoder_layers": 15,
                "encoder_embed_dim": 512,
                "encoder_ffn_embed_dim": 2048,
                "encoder_attention_heads": 64,
                "emb_dropout": 0.1,
                "dropout": 0.1,
                "attention_dropout": 0.1,
                "activation_dropout": 0.0,
                "max_seq_len": 512,
                "activation_fn": "gelu",
                "delta_pair_repr_norm_loss": -1.0,
                "masked_token_loss": -1.0,
                "masked_coord_loss": -1.0,
                "masked_dist_loss": -1.0,
                "noise_type": "uniform",
                "noise": 1.0,
            })
            self.config = config
        else:
            self.config = YamlHandler(config_path).read_yaml()

        # 加载模型
        self.model = UniMolModel(self.config, self.dictionary)
        state = torch.load(weights_path, map_location="cpu",
                           weights_only=False)
        if "model" in state:
            state = state["model"]

        # 检查embed_tokens大小，自动扩展词典
        embed_weight = state["embed_tokens.weight"]
        if embed_weight.shape[0] != len(self.dictionary):
            extra = embed_weight.shape[0] - len(self.dictionary)
            print(f"  词典大小({len(self.dictionary)})与模型({embed_weight.shape[0]})不匹配，扩展{extra}个token")
            for i in range(extra):
                self.dictionary.add_symbol(f"[EXTRA_{i}]")
            # 重建模型
            self.model = UniMolModel(self.config, self.dictionary)
            # 重新从state取embed
            state = torch.load(weights_path, map_location="cpu")["model"]

        new_state = {}
        for k, v in state.items():
            if k.startswith("unimol."):
                new_state[k[7:]] = v
            elif k.startswith("model."):
                new_state[k[6:]] = v
            else:
                new_state[k] = v

        self.model.load_state_dict(new_state, strict=False)
        self.model.to(self.device)
        self.model.eval()

        # 修复: 替换forward方法，只返回encoder表示
        self._original_forward = self.model.forward
        self.model.forward = self._encoder_forward

        # 距离归一化参数 (预训练时的统计量)
        self.dist_mean = 6.0
        self.dist_std = 3.0

        print(f"Uni-Mol模型已加载: {weights_path}")
        print(f"  词典大小: {len(self.dictionary)}")
        print(f"  设备: {self.device}")

    def _encoder_forward(self, src_tokens, src_distance, src_coord, src_edge_type,
                         encoder_masked_tokens=None, **params):
        """只提取encoder表示，不依赖任务头"""
        padding_mask = src_tokens.eq(self.model.padding_idx)
        if not padding_mask.any():
            padding_mask = None
        x = self.model.embed_tokens(src_tokens)

        n_node = src_distance.size(-1)
        gbf_feature = self.model.gbf(src_distance, src_edge_type)
        gbf_result = self.model.gbf_proj(gbf_feature)
        graph_attn_bias = gbf_result.permute(0, 3, 1, 2).contiguous()
        graph_attn_bias = graph_attn_bias.view(-1, n_node, n_node)

        encoder_rep, encoder_pair_rep, delta_encoder_pair_rep, x_norm, _ = \
            self.model.encoder(x, padding_mask=padding_mask, attn_mask=graph_attn_bias)

        # 提取CLS token的表示 (第一个token)
        mol_repr_cls = encoder_rep[:, 0, :]  # (batch, 512)
        # 提取原子级别的表示
        atom_repr = encoder_rep  # (batch, seq_len, 512)
        # 提取对表示
        pair_repr = encoder_pair_rep

        return {
            "mol_repr_cls": mol_repr_cls,
            "atom_repr": atom_repr,
            "pair_repr": pair_repr,
        }

    def _preprocess(self, smiles, seed=42, num_conf=10):
        """SMILES → Uni-Mol输入格式"""
        atoms, coords, _ = inner_smi2coords(
            smiles, seed=seed, mode="fast", remove_hs=False
        )

        # tokenize
        tokens = np.array(
            [self.dictionary.index(a) for a in atoms],
            dtype=np.int64
        )

        # 加CLS/SEP token
        cls_id = self.dictionary.index("[CLS]")
        sep_id = self.dictionary.index("[SEP]")

        n = len(tokens)
        input_ids = np.concatenate([[cls_id], tokens, [sep_id]])

        # 坐标 (CLS和SEP用0坐标)
        pad_coord = np.zeros((1, 3), dtype=np.float32)
        coords = np.concatenate([pad_coord, coords, pad_coord], axis=0)

        # 距离矩阵
        diff = coords[:, None, :] - coords[None, :, :]
        dist = np.linalg.norm(diff, axis=-1).astype(np.float32)

        # 归一化距离
        dist = (dist - self.dist_mean) / self.dist_std

        # edge_type (基于原子的边类型)
        edge_type = np.zeros_like(dist, dtype=np.int64)
        for i, a1 in enumerate(input_ids):
            for j, a2 in enumerate(input_ids):
                edge_type[i, j] = a1 * len(self.dictionary) + a2

        return {
            "src_tokens": torch.LongTensor(input_ids).unsqueeze(0),
            "src_distance": torch.FloatTensor(dist).unsqueeze(0),
            "src_coord": torch.FloatTensor(coords).unsqueeze(0),
            "src_edge_type": torch.LongTensor(edge_type).unsqueeze(0),
        }

    def extract_one(self, smiles: str) -> np.ndarray:
        """提取单个分子的嵌入 (CLS token的表示)"""
        inputs = self._preprocess(smiles)

        # 转GPU
        for k in inputs:
            if isinstance(inputs[k], torch.Tensor):
                inputs[k] = inputs[k].to(self.device)

        with torch.no_grad():
            output = self.model(**inputs)
            emb = output["mol_repr_cls"].cpu().numpy()

        return emb[0]  # (512,)

    def extract(self, smiles_list: list, batch_size=16, verbose=True) -> np.ndarray:
        """批量提取嵌入"""
        embeddings = []
        total = len(smiles_list)
        for i in range(0, total, batch_size):
            batch = smiles_list[i:i + batch_size]
            batch_embs = []
            for smi in batch:
                try:
                    emb = self.extract_one(smi)
                    batch_embs.append(emb)
                except Exception as e:
                    if verbose:
                        print(f"  [{i + len(batch_embs) + 1}/{total}] 错误: {smi[:30]}... → {e}")
                    batch_embs.append(np.zeros(512, dtype=np.float32))

            embeddings.extend(batch_embs)
            if verbose and (i + batch_size) % 100 == 0:
                print(f"  [{min(i + batch_size, total)}/{total}] 已处理...")

        return np.array(embeddings)


if __name__ == "__main__":
    # 测试
    BASE = Path(__file__).parent
    WEIGHTS = BASE / "models/unimol/models--dptech--Uni-Mol-Models/snapshots/9f19c45c718192888a1c8a1c905f69f0755ea502"

    extractor = UniMolEmbedding(
        weights_path=str(WEIGHTS / "mol_pre_all_h_220816.pt"),
        dict_path=str(WEIGHTS / "mol.dict.txt"),
    )

    # 测试单个分子
    emb = extractor.extract_one("c1ccccc1")
    print(f"\n苯的嵌入: shape={emb.shape}, 均值={emb.mean():.6f}, 标准差={emb.std():.6f}")

    # 测试批量
    test_smiles = ["c1ccccc1", "CC(=O)Oc1ccccc1C(=O)O", "CN1C=NC2=C1C(=O)N(C(=O)N2C)C"]
    embs = extractor.extract(test_smiles)
    print(f"\n批量嵌入: shape={embs.shape}")

    # 验证嵌入质量: 相似分子嵌入应该接近
    from sklearn.metrics.pairwise import cosine_similarity
    sim = cosine_similarity(embs)
    print(f"\n余弦相似度矩阵:")
    print(sim)
    print(f"\n苯 vs 阿司匹林: {sim[0, 1]:.4f}")
    print(f"苯 vs 咖啡因: {sim[0, 2]:.4f}")
