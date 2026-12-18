"""小飞机网盘（feijipan.com）工具集：CLI + MCP Server + Skill。

三个组件共用同一套协议实现（``feijipan_kit.client``），行为完全一致：

* CLI      ``feijipan <command>`` / ``python -m feijipan_kit <command>``
* MCP      ``feijipan-mcp`` / ``python -m feijipan_kit serve``（stdio）
* Skill    ``skills/feijipan/SKILL.md``（提示词层，调用上面两者）

本包只做协议封装，不包含任何官方客户端代码；接口为网页/客户端私有接口，
随时可能变更，使用前请阅读 README 中的免责声明。
"""

__version__ = "0.1.1"

__all__ = ["__version__"]
