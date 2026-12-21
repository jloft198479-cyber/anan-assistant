"""运行时版本号。

`pyproject.toml` 的 `version` 是发行版本（打包/索引口径），这里是**程序自己报出来的那个**，
右键「关于」显示的就是它。两处必须一致——改版本时一起改，`tests/test_packaging.py` 会比对。

为什么单独一个模块而不是写在 `__init__.py` 里：业务层（`pet.py` 的关于框）要读它，
而 `tools/business_imports.txt` 的 S1 白名单只认「真有其物」的模块——包根的
`__version__` 是个属性不是模块，直接 `from . import __version__` 会被判红。
"""

__version__ = "0.2.0"