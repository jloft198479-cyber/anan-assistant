"""数字人的表现层：形象包 + 表情调度，与窗口、语音完全解耦。

加一个新形象＝准备一个文件夹（avatar.json + frames/*.webp），
再把 pet.py 里的 avatar_dir() 指过去；窗口代码不用改。
"""

from .animator import AvatarAnimator, Pose
from .pack import AvatarError, AvatarPack, load_pack

__all__ = ["AvatarAnimator", "AvatarError", "AvatarPack", "Pose", "load_pack"]
