"""本地 Qwen2.5-7B DPO 模型推理接口(独立模块,不影响现有 DeepSeek 流程)

本模块是对「使用本地模型」这一方式的独立实现,现有 DeepSeek API 流程完全不受影响。
任何需要本地推理的代码都可以 import 使用:

    from core.local_llm import get_local_llm, local_chat

    llm = get_local_llm()           # 单例,首次加载约 30-60s
    reply = llm.chat("你的提示词")  # 返回字符串

    # 或一行调用(内部自动单例)
    reply = local_chat("你的提示词")

配置(在项目根 .env 设置,路径不写死):
    LOCAL_MODEL_PATH     本地模型权重目录(必需,未配置时调用会报错)
    LOCAL_QUANTIZATION   量化档位:4bit(默认) / 8bit / fp16 / bf16
    LOCAL_DEVICE         设备:auto(默认) / cuda / cpu
    LOCAL_MAX_NEW_TOKENS 生成长度上限,默认 2048

量化与显存(Qwen2.5-7B-Instruct DPO):
    4bit  ≈ 4G   (NF4,推荐,与 MCCE-COT 训练端配置一致)
    8bit  ≈ 7G
    fp16  ≈ 15G  (bf16 不量化,需 16G+ 显存)

注意:
    - 4-bit / 8-bit 量化模型由 accelerate 自动 dispatch 到 GPU,不要手动 .cuda()
    - 提示词走 ChatML(apply_chat_template),enable_thinking=False
    - 本模块自带 load_dotenv,会读取项目根 .env;若主程序已加载过 .env 也兼容
"""
import os
import logging
from pathlib import Path
from dotenv import load_dotenv

logger = logging.getLogger("local_llm")
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter('[%(asctime)s] %(name)s %(levelname)s: %(message)s', datefmt='%H:%M:%S'))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

# ──────────────────────────────────────────────────────
# 配置(从项目根 .env 读取,路径不写死)
# ──────────────────────────────────────────────────────
_ROOT = Path(__file__).resolve().parent.parent  # core/ 的上级 = 项目根
_env_file = _ROOT / ".env"
if _env_file.exists():
    load_dotenv(_env_file)

MODEL_PATH = os.environ.get("LOCAL_MODEL_PATH")  # 必须在 .env 配置,未配置时为 None
QUANTIZATION = os.environ.get("LOCAL_QUANTIZATION", "4bit").lower()
DEVICE = os.environ.get("LOCAL_DEVICE", "auto")
MAX_NEW_TOKENS = int(os.environ.get("LOCAL_MAX_NEW_TOKENS", "2048"))


def _build_quant_config(quantization: str):
    """根据量化档位返回 BitsAndBytesConfig 或 None(不量化)

    与 MCCE-COT model/LLM.py 的 _QWEN_4BIT_CONFIG 保持一致。
    """
    import torch
    from transformers import BitsAndBytesConfig

    quantization = quantization.lower()
    if quantization in ("4bit", "nf4"):
        return BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_compute_dtype=torch.bfloat16,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_use_double_quant=True,
        )
    elif quantization in ("8bit", "int8"):
        return BitsAndBytesConfig(load_in_8bit=True)
    elif quantization in ("fp16", "bf16", "none", "fp32"):
        return None  # 不量化,用 torch_dtype=torch.bfloat16
    else:
        raise ValueError(f"未知量化档位: {quantization}(支持: 4bit/8bit/fp16/bf16)")


class LocalQwenLLM:
    """本地 Qwen2.5-7B DPO 模型推理封装

    单例使用(见 get_local_llm),避免重复加载 4G+ 权重。
    """

    def __init__(self, model_path: str = None, quantization: str = None, device: str = None):
        self.model_path = model_path or MODEL_PATH
        self.quantization = (quantization or QUANTIZATION).lower()
        self.device = device or DEVICE
        self.tokenizer = None
        self.model = None
        self._load()

    def _load(self):
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        if not self.model_path:
            raise RuntimeError(
                "未配置 LOCAL_MODEL_PATH！请在项目根 .env 文件中设置,例如:\n"
                "LOCAL_MODEL_PATH=F:/Internship/药物分子设计/mcce_cot_code_data/tmp/dpo_model_round12"
            )
        if not Path(self.model_path).exists():
            raise FileNotFoundError(
                f"本地模型路径不存在: {self.model_path}\n"
                f"请在 .env 文件中检查 LOCAL_MODEL_PATH 配置"
            )

        logger.info(f"[local_llm] 加载模型: {self.model_path}")
        logger.info(f"[local_llm] 量化档位: {self.quantization}, device: {self.device}")

        self.tokenizer = AutoTokenizer.from_pretrained(
            self.model_path, trust_remote_code=True
        )

        quant_config = _build_quant_config(self.quantization)
        if quant_config is not None:
            # 4bit / 8bit:用 quantization_config,由 accelerate 自动 dispatch,不要手动 .cuda()
            self.model = AutoModelForCausalLM.from_pretrained(
                self.model_path,
                quantization_config=quant_config,
                device_map=self.device,
                trust_remote_code=True,
            )
        else:
            # fp16/bf16 不量化
            self.model = AutoModelForCausalLM.from_pretrained(
                self.model_path,
                torch_dtype=torch.bfloat16,
                device_map=self.device,
                trust_remote_code=True,
            )

        self.model.eval()
        logger.info("[local_llm] 模型加载完成")

    def chat(
        self,
        prompt: str,
        system_prompt: str = None,
        max_new_tokens: int = None,
        temperature: float = 0.7,
        top_p: float = 0.95,
        do_sample: bool = True,
    ) -> str:
        """对话推理

        Args:
            prompt: 用户输入(任务指令)
            system_prompt: 可选 system 提示,不传则用模板默认 Qwen system prompt
            max_new_tokens: 生成长度上限,默认 LOCAL_MAX_NEW_TOKENS(2048)
            temperature: 采样温度,默认 0.7
            top_p: 默认 0.95
            do_sample: 默认 True(贪心解码时设 False)

        Returns:
            模型生成的文本(已去除 ChatML 标记,只保留 assistant 回复)
        """
        import torch

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        text = self.tokenizer.apply_chat_template(
            messages,
            tokenize=False,
            add_generation_prompt=True,
            enable_thinking=False,
        )
        inputs = self.tokenizer([text], return_tensors="pt").to(self.model.device)

        with torch.no_grad():
            outputs = self.model.generate(
                **inputs,
                max_new_tokens=max_new_tokens or MAX_NEW_TOKENS,
                do_sample=do_sample,
                temperature=temperature,
                top_p=top_p,
                pad_token_id=self.tokenizer.eos_token_id,
            )

        reply = self.tokenizer.decode(outputs[0], skip_special_tokens=True)
        # 只取 assistant 回复部分(apply_chat_template 已把完整对话拼进 inputs)
        if "<|im_start|>assistant" in reply:
            reply = reply.split("<|im_start|>assistant")[-1]
        reply = reply.replace("<|im_end|>", "").strip()
        return reply


# ──────────────────────────────────────────────────────
# 单例
# ──────────────────────────────────────────────────────
_LLM_INSTANCE = None
_CURRENT_QUANT = None  # 当前已加载的量化档位,用于检测切换


def get_local_llm(model_path: str = None, quantization: str = None, device: str = None) -> LocalQwenLLM:
    """获取本地模型单例(首次调用加载,后续复用)

    可选参数仅在首次调用生效,后续调用忽略(已加载的实例复用)。
    """
    global _LLM_INSTANCE
    if _LLM_INSTANCE is None:
        _LLM_INSTANCE = LocalQwenLLM(
            model_path=model_path, quantization=quantization, device=device
        )
    return _LLM_INSTANCE


def local_chat(prompt: str, **kwargs) -> str:
    """一行调用本地模型(内部自动单例)

    例: local_chat("设计一个 HIV-1 蛋白酶抑制剂")
    """
    return get_local_llm().chat(prompt, **kwargs)


def reset_local_llm():
    """释放当前单例(切换模型路径/量化档位时调用)"""
    global _LLM_INSTANCE, _CURRENT_QUANT
    _LLM_INSTANCE = None
    _CURRENT_QUANT = None


_LCHF_CACHE = None


def _get_lchf_classes():
    """延迟 import + 定义 LocalChatModel(仅在需要 LangChain 集成时)

    HuggingFacePipeline 不支持原生异步(ChatHuggingFace._agenerate 对 pipeline
    分支会 raise NotImplementedError),而 LangGraph 的 astream_events 走异步路径。
    LocalChatModel 覆盖 _agenerate,回退到线程池跑同步 _generate,使本地模型能
    驱动 ReAct Agent。
    """
    global _LCHF_CACHE
    if _LCHF_CACHE is None:
        from langchain_huggingface import ChatHuggingFace, HuggingFacePipeline

        class LocalChatModel(ChatHuggingFace):
            def _generate(self, messages, stop=None, run_manager=None, stream=None, **kwargs):
                """覆盖:bind_tools 绑定的 tools 走 apply_chat_template(tools=) 注入,
                解析 <tool_call> 转 tool_calls(父类 pipeline 分支不注入 tools)"""
                import json, re, torch
                from langchain_core.messages import AIMessage
                from langchain_core.outputs import ChatResult, ChatGeneration

                tools = kwargs.pop("tools", None)
                if not tools:
                    return super()._generate(messages, stop, run_manager, stream, **kwargs)

                base = get_local_llm()
                tokenizer = base.tokenizer
                model = base.model
                role_map = {"human": "user", "ai": "assistant", "system": "system", "tool": "tool"}
                msg_dicts = [{"role": role_map.get(m.type, m.type), "content": m.content} for m in messages]
                text = tokenizer.apply_chat_template(
                    msg_dicts, tools=tools, tokenize=False,
                    add_generation_prompt=True, enable_thinking=False,
                )
                inputs = tokenizer([text], return_tensors="pt").to(model.device)
                with torch.no_grad():
                    outputs = model.generate(
                        **inputs, max_new_tokens=512, do_sample=True,
                        temperature=0.7, top_p=0.95, pad_token_id=tokenizer.eos_token_id,
                    )
                reply = tokenizer.decode(outputs[0], skip_special_tokens=True)
                if "<|im_start|>assistant" in reply:
                    reply = reply.split("<|im_start|>assistant")[-1]
                reply = reply.replace("<|im_end|>", "").strip()

                # 解析 <tool_call>...</tool_call>(非贪婪到闭合标签,支持嵌套 JSON)
                tool_calls = []
                for m in re.finditer(r"<tool_call>\s*(.*?)\s*</tool_call>", reply, re.DOTALL):
                    try:
                        obj = json.loads(m.group(1).strip())
                        tool_calls.append({
                            "name": obj.get("name", ""),
                            "args": obj.get("arguments", {}) or {},
                            "id": f"call_{len(tool_calls)}",
                            "type": "tool_call",
                        })
                    except json.JSONDecodeError:
                        pass
                content = "" if tool_calls else reply
                msg = AIMessage(content=content, tool_calls=tool_calls)
                return ChatResult(generations=[ChatGeneration(message=msg)])

            async def _agenerate(self, messages, stop=None, run_manager=None, stream=None, **kwargs):
                import asyncio
                return await asyncio.to_thread(
                    self._generate, messages, stop, None, stream, **kwargs
                )

            async def _astream(self, messages, stop=None, run_manager=None, *, stream=None, **kwargs):
                import asyncio, json
                from langchain_core.messages import AIMessageChunk
                # HuggingFacePipeline 无原生异步流,回退到线程池跑同步 _generate,
                # 把完整结果作为单个 AIMessageChunk yield(含 tool_call_chunks 以保留工具调用)
                result = await asyncio.to_thread(
                    self._generate, messages, stop, None, stream, **kwargs
                )
                msg = result.generations[0].message
                # tool_call_chunks.args 必须是 JSON 字符串(pydantic 校验要求)
                tcc = [{"name": tc["name"], "args": json.dumps(tc["args"], ensure_ascii=False),
                        "id": tc["id"], "index": i, "type": "tool_call_chunk"}
                       for i, tc in enumerate(msg.tool_calls)]
                from langchain_core.outputs import ChatGenerationChunk
                yield ChatGenerationChunk(message=AIMessageChunk(content=msg.content, tool_call_chunks=tcc))

        _LCHF_CACHE = (LocalChatModel, HuggingFacePipeline)
    return _LCHF_CACHE


def get_local_chat_model(quantization: str = None):
    """返回 LangChain ChatModel 实例(支持 bind_tools,可接入 ReAct Agent)

    复用本地模型单例(tokenizer/model),量化档位变化时自动重新加载。
    用于替代 DeepSeek 的 ChatOpenAI 接入 agent/graph.py 的 create_react_agent。
    返回 LocalChatModel(ChatHuggingFace 子类),已修复异步兼容。
    """
    global _CURRENT_QUANT
    LocalChatModel, HuggingFacePipeline = _get_lchf_classes()

    quantization = (quantization or QUANTIZATION).lower()
    # 量化档位变化时释放旧实例,强制重新加载
    if _LLM_INSTANCE is not None and _CURRENT_QUANT != quantization:
        reset_local_llm()

    base = get_local_llm(quantization=quantization)
    _CURRENT_QUANT = quantization

    # 用 transformers pipeline 包装已加载的 model/tokenizer,再交给 LangChain
    from transformers import pipeline as hf_pipeline
    pipe_obj = hf_pipeline(
        "text-generation",
        model=base.model,
        tokenizer=base.tokenizer,
        max_new_tokens=MAX_NEW_TOKENS,
        do_sample=True,
        temperature=0.7,
        top_p=0.95,
        pad_token_id=base.tokenizer.eos_token_id,
        return_full_text=False,  # 只返回新生成部分,不含输入 prompt
    )
    pipe = HuggingFacePipeline(pipeline=pipe_obj)
    return LocalChatModel(llm=pipe)


if __name__ == "__main__":
    # 简单测试入口: python -m core.local_llm "你的提示词"
    import sys

    prompt = " ".join(sys.argv[1:]) or "请用一句话介绍阿司匹林的合成方法。"
    print(f"[输入] {prompt}\n")
    reply = local_chat(prompt)
    print(f"[输出] {reply}")
