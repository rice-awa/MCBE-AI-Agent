"""系统提示词加载。

``prompts/system/*.md`` 按文件名升序拼接；只读取目录直接子级，不递归。
启动时加载一次，运行期不热重载。文件名只是排序依据，不写入提示词正文。
"""

from __future__ import annotations

from pathlib import Path


class PromptConfigurationError(ValueError):
    """提示词目录或内容不可用。"""


def load_system_prompt(prompt_dir: Path) -> str:
    """读取并按文件名升序拼接 ``prompt_dir`` 下的 markdown 片段。"""

    if not prompt_dir.is_dir():
        raise PromptConfigurationError(
            f"prompt directory not found: {prompt_dir}; set agent.prompt_dir"
        )
    files = sorted(prompt_dir.glob("*.md"), key=lambda path: path.name)
    if not files:
        raise PromptConfigurationError(
            f"no *.md files in prompt directory: {prompt_dir}"
        )

    chunks: list[str] = []
    for file in files:
        try:
            text = file.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError) as exc:
            raise PromptConfigurationError(
                f"cannot read prompt file: {file} ({type(exc).__name__})"
            ) from exc
        if text:
            chunks.append(text)
    if not chunks:
        raise PromptConfigurationError(
            f"all prompt files are empty: {prompt_dir}"
        )
    return "\n\n".join(chunks)


__all__ = ["PromptConfigurationError", "load_system_prompt"]
