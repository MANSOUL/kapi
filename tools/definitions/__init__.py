"""工具定义包：每类原语一个文件（file/browser/sandbox）。

各模块只暴露 specs(tenant) -> list，拼 LangChain 工具的事归
tools/registry.py；原语只做参数校验 + 调 agent/infra 层，
业务规则在 skills/（技能文档）和 domain/（纯规则）里。
"""
