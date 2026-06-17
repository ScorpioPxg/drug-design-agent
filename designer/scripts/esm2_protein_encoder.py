"""
ESM-2 650M 蛋白编码器
冻结预训练权重，提取蛋白序列嵌入向量（1280维）

用法:
    encoder = ESM2ProteinEncoder()
    emb = encoder.encode_one("MVLSPADKTNVKAAWGKVGAHAGEYGAEALERMFLSFPTTKTYFPHFDLSH")
    # emb.shape = (1280,)
"""

import numpy as np
import torch
from pathlib import Path


class ESM2ProteinEncoder:
    """ESM-2 650M 冻结蛋白编码器"""

    MODEL_NAME = "esm2_t33_650M_UR50D"
    EMBED_DIM = 1280
    MAX_LENGTH = 1022  # ESM-2 最大有效残基数（含 BOS/EOS token 共 1024）

    def __init__(self, device: str = None, use_fp16: bool = True):
        if device is None:
            device = "cuda" if torch.cuda.is_available() else "cpu"
        self.device = device
        self.use_fp16 = use_fp16 and device == "cuda"
        self._model = None
        self._alphabet = None

    def _load_model(self):
        if self._model is not None:
            return
        import esm
        print(f"加载 ESM-2 {self.MODEL_NAME}...")
        model, alphabet = esm.pretrained.esm2_t33_650M_UR50D()
        model = model.eval()
        if self.use_fp16:
            model = model.half()
        model = model.to(self.device)
        self._model = model
        self._alphabet = alphabet
        print(f"ESM-2 已加载 ({self.device}, {'fp16' if self.use_fp16 else 'fp32'})")

    def encode_one(self, sequence: str) -> np.ndarray:
        """编码单条蛋白序列 → (1280,) numpy"""
        self._load_model()
        seq = sequence[:self.MAX_LENGTH]
        tokens = self._alphabet.encode(seq)
        tokens = torch.tensor(tokens, dtype=torch.long).unsqueeze(0).to(self.device)
        with torch.no_grad():
            result = self._model(tokens, repr_layers=[33])
        # 取第33层的表征，跳过 BOS(0) 和 EOS(-1) token
        emb = result["representations"][33][0, 1:-1, :]  # (L, 1280)
        emb = emb.mean(dim=0)  # (1280,)
        return emb.float().cpu().numpy()

    def encode_batch(self, sequences: list, batch_size: int = 4) -> np.ndarray:
        """批量编码蛋白序列 → (N, 1280) numpy"""
        self._load_model()
        all_embs = []
        for i in range(0, len(sequences), batch_size):
            batch = sequences[i:i + batch_size]
            # 截断 + 编码
            batch_tokens = []
            for seq in batch:
                seq = seq[:self.MAX_LENGTH]
                tokens = self._alphabet.encode(seq)
                batch_tokens.append(tokens)
            # Padding
            max_len = max(len(t) for t in batch_tokens)
            padded = torch.zeros(len(batch_tokens), max_len + 2, dtype=torch.long)
            for j, tokens in enumerate(batch_tokens):
                padded[j, 0] = self._alphabet.cls_idx
                padded[j, 1:1 + len(tokens)] = torch.tensor(tokens)
                padded[j, 1 + len(tokens)] = self._alphabet.eos_idx
            padded = padded.to(self.device)
            with torch.no_grad():
                result = self._model(padded, repr_layers=[33])
            emb = result["representations"][33]  # (B, L, 1280)
            # Mean pooling（跳过 BOS/EOS，考虑 padding）
            for j in range(len(batch)):
                length = len(batch_tokens[j])
                e = emb[j, 1:1 + length, :].mean(dim=0)
                all_embs.append(e.float().cpu().numpy())
        return np.stack(all_embs)


if __name__ == "__main__":
    encoder = ESM2ProteinEncoder()
    # 测试 HIV-1 蛋白酶
    seq = "PQITLWQRPLVTIKIGGQLKEALLDTGADDTVLEEMSLPGRWKPKMIGGIGGFIKVRQYDQILIEICGHKAIGTVLVGPTPVNIIGRNLLTQIGCTLNF"
    emb = encoder.encode_one(seq)
    print(f"序列长度: {len(seq)}, 嵌入维度: {emb.shape}, 均值: {emb.mean():.4f}")
