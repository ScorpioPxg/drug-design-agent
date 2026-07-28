# -*- coding: utf-8 -*-
"""
从 ODesign 生成的 CIF 提取配体（binder）SMILES。
在 odesign conda 环境跑（依赖 biotite + obabel）。

用法: python _extract_ligand.py <cif_path>
输出: 配体 SMILES（每行一个，可能有多个配体）
"""
import sys
import io
import os
import subprocess
import tempfile

import biotite.structure.io.pdbx as pdbx
import biotite.structure.io.pdb as pdbio

cif_path = sys.argv[1]
cif = pdbx.CIFFile.read(cif_path)
struct = pdbx.get_structure(cif, model=1)

# 配体 = hetero（非 polymer）且非水
mask = struct.hetero
mask = mask & (struct.res_name != "HOH") & (struct.res_name != "WAT")
lig = struct[mask]
if lig.array_length() == 0:
    sys.exit(0)

# 写配体到临时 PDB
tmp = tempfile.NamedTemporaryFile(suffix=".pdb", delete=False, mode="w")
pdb_file = pdbio.PDBFile()
pdb_file.set_structure(lig)
buf = io.StringIO()
pdb_file.write(buf)
tmp.write(buf.getvalue())
tmp.close()

# 支持 --output-format smi/pdb（默认 smi）
output_format = "smi"
if "--output-format" in sys.argv:
    idx = sys.argv.index("--output-format")
    if idx + 1 < len(sys.argv):
        output_format = sys.argv[idx + 1]

if output_format == "pdb":
    # 输出配体 PDB 文件路径（保留 3D，不删除）
    print(tmp.name)
else:
    # 输出 SMILES（obabel 感知键）
    result = subprocess.run(
        ["obabel", tmp.name, "-osmi"], capture_output=True, text=True, timeout=60
    )
    os.unlink(tmp.name)
    for line in result.stdout.splitlines():
        line = line.strip()
        if line:
            print(line.split()[0])
