"""Standalone Updater 的行为版本。

这个数字与发布版本（``APP_VERSION``）无关：只有 Updater 自身的逻辑变化时
才递增（见 docs/auto_update.md §8.4）。Updater 用它判断“目标版本的
Updater 是否值得在安装前替换自己”，而不是比较二进制哈希——PyInstaller
产物不可复现，每次构建的字节都不同。

同一份常量会被打包进 ``Updater.exe``（Updater 读取自己的值）并写进签名 v2
清单的 ``updater.version``（发布端读取），两边必须来自这个模块。当前版本的
Updater 记为 3（3 起处理历史工作进程占用并在增量预检原地重试）：``updater`` 对象里
没有 ``version`` 或值为 0 时都不会触发自更新。
"""
from __future__ import annotations

UPDATER_VERSION = 3

__all__ = ["UPDATER_VERSION"]
