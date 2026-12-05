"""系统提示词加载。

提示词是单个 markdown 文件（``agent.system_prompt_file``，默认
``prompts/system.md``）。启动时加载一次，运行期不热重载；文件内容去掉首尾空白
后作为完整系统提示词。
"""

from __future__ import annotations

from pathlib import Path


class PromptConfigurationError(ValueError):
    """提示词文件或内容不可用。"""


def load_system_prompt(prompt_file: Path) -> str:
    """读取并返回单个提示词文件的内容。"""

    if not prompt_file.is_file():
        raise PromptConfigurationError(
            f"prompt file not found: {prompt_file}; set agent.system_prompt_file"
        )
    try:
        text = prompt_file.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise PromptConfigurationError(
            f"cannot read prompt file: {prompt_file} ({type(exc).__name__})"
        ) from exc
    if not text:
        raise PromptConfigurationError(f"prompt file is empty: {prompt_file}")
    return text


__all__ = ["PromptConfigurationError", "load_system_prompt"]
