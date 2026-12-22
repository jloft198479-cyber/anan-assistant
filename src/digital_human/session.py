"""这节课：唯一能回答"现在摊着哪些文件、正看哪份"的对象。

三层归属（详见 `docs/数字人信息归属与分层调整方案.md`）：
**老师**（长期档案）／**这一摊文件**（Session，随进程活）／**放映坐标**（页码）。
本模块只管中间那层。它不碰窗口；**除了人设档案，它也不碰磁盘**——
落盘的东西迟早和这一摊对不上（口径 D13 / D20）。

规矩（很重要，走样就白做）：

- **外部事实由桌宠报进来**：窗口里开着哪份、在不在放映（`watch`）；
- **老师的意思由桌宠报进来**：点标签选哪份（`pin`）、备好了哪份（`mark_prepared`）；
- **谁要问"现在摊着什么、正看哪份"都问它** —— 桌宠、标签条、卡片、右键菜单、
  备课框都不许自己记第二份。清单只在这里活一份，两个视图读同一个答案。

**当前是哪份，只看"最后一次动作"**（2026-11-02 扁平化）：

- 打开 / 切换窗口里的文件 → 它成为当前；
- 点标签 / 右键改用 → 点的那份成为当前；
- 正在放映 → 屏幕那份强制成为当前（页码只能从它来）；
- 拖入文件时如果已经有一份当前，只加文件、不改当前；
- 关掉窗口不清空当前，老师关掉重开还是同一份。

换当前＝上一位下课（`_leave`）：笔记、页码、删除记号跟着散，
**但桌面清单不散**——换看的哪份是"整理桌面"，不是换一摊（D20）。
清单一空（`materials` 为空）就算这一摊结束，桌宠据此把旧话和课件一起作废
（D21/D32：判的是状态，不是老师按了哪个键）。
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass

from . import intake
from .prep import PrepNote, same_file


@dataclass(frozen=True)
class Deck:
    """当前这份：哪份，凭什么算当前。"""

    path: str | None = None
    source: str = intake.SOURCE_NONE

    def __bool__(self) -> bool:
        return bool(self.path)


class Session:
    """一节课。老师换课就换一节，本对象里的东西跟着散。"""

    def __init__(self) -> None:
        # 当前指针：老师最后一次动作指向的那份
        self._current: str | None = None
        self._source = intake.SOURCE_NONE
        # 外部事实：窗口里开着哪份、在不在放映
        self._file: str | None = None
        self._showing = False
        # 这节课的备课结果
        self._prepared: str | None = None
        # 备出来的笔记：键是那份笔记的主件（主讲件，没主讲件就是文件夹）。
        # 它是"从这批文件学到的东西"，跟着桌面走——文件移走，笔记跟着没（D21）。
        self._notes: dict[str, PrepNote] = {}
        self._page: int | None = None
        # 已挂内容：谁在手上、什么版本、好没好。加载本身由 PetVoice 执行，
        # 这里只记状态，避免界面/回答各读一套。
        self._loaded_path: str | None = None
        self._loaded_version: tuple[int, int, float] | None = None
        self._loaded_lesson: object | None = None
        self._status = "empty"          # empty / loading / ready / failed
        self._loading = False
        self._preparing = False
        # 上次认定"老师正在讲的"是哪份：只用来认换课，不是当前的答案
        self._presented: str | None = None
        # 老师从这一课里删掉的那份：编辑窗口还开着也不算当前
        self._suppressed: str | None = None
        # 现在桌上摊着哪些文件（按拖入顺序）。软件只认这一份答案（D20）。
        self._materials: list[str] = []
        # 桌上删过东西、还没按新清单重备好：这段时间旧资料不许再拿去答（B1/B4）。
        self._dirty = False

    # ---------- 问 ----------

    @property
    def deck(self) -> Deck:
        """现在讲哪份。整个软件里唯一能回答这个问题的属性。"""
        return Deck(self._current, self._source)

    @property
    def path(self) -> str | None:
        return self._current

    @property
    def source(self) -> str:
        return self._source

    @property
    def prepared(self) -> str | None:
        """最近一次真备好的哪份。只表示"备过"，不等于当前。"""
        return self._prepared

    @property
    def materials_dirty(self) -> bool:
        """桌上刚删过资料、新的备课结果还没回来：旧内容一律不许再答。"""
        return self._dirty

    def note_for(self, path: str | None) -> PrepNote | None:
        """这份文件备过课没有：这一摊学到的东西只在这里存一份，谁要问都来问它。

        三步认：① 它就是某份笔记的主讲件；② 它在那份笔记读过的清单里（老师上课放的
        常常是摊里另一份课件，整摊照样归这份笔记管）；③ 那节只用资料、它在那个
        文件夹里——和原来 `prep.find_for` 同一个口径，只是这本账活在内存。
        前两步都认得出时取最新的那份：换过主讲件重备，旧清单就不能再用了。
        """
        if not path:
            return None
        candidates: list[PrepNote] = []
        direct = self._note_at(path)
        if direct is not None:
            candidates.append(direct)
        candidates.extend(
            note for note in self._notes.values()
            if note is not direct and any(
                item.get("path") and same_file(str(item["path"]), path)
                for item in note.sources
            )
        )
        if candidates:
            return max(candidates, key=lambda note: note.created)
        parent = os.path.dirname(str(path).rstrip("\\/"))
        if not parent:
            return None
        note = self._note_at(parent)
        return note if (note is not None and not note.main_file) else None

    def _note_at(self, target: str) -> PrepNote | None:
        for anchor, note in self._notes.items():
            if same_file(anchor, target):
                return note
        return None

    @property
    def page(self) -> int | None:
        return self._page

    @property
    def loaded_path(self) -> str | None:
        return self._loaded_path

    @property
    def loaded_version(self) -> tuple[int, int, float] | None:
        return self._loaded_version

    @property
    def loaded_lesson(self) -> object | None:
        return self._loaded_lesson

    @property
    def status(self) -> str:
        return self._status

    @property
    def loading(self) -> bool:
        return self._loading

    @property
    def preparing(self) -> bool:
        return self._preparing

    @property
    def showing(self) -> bool:
        return self._showing

    @property
    def window_file(self) -> str | None:
        """窗口里开着的那份（放映或编辑）。它是外部事实，不是判断结果。"""
        return self._file

    @property
    def locked(self) -> str | None:
        """正在放映的屏幕那份：当前只能是它（页码锚点）。

        **这是全软件唯一一条"谁不许被换掉"的规则**：点标签、右键改用、
        备课完成、删除清单，全都问它，不许各写一套。
        """
        return self._file if (self._showing and self._file) else None

    # ---------- 桌面清单：这一摊摊着哪些文件 ----------

    @property
    def materials(self) -> tuple[str, ...]:
        """现在摊着的文件，按拖入顺序。标签条和备课框读的是同一个答案。"""
        return tuple(self._materials)

    def has_material(self, path: str) -> bool:
        return any(same_file(item, path) for item in self._materials)

    def add_materials(self, paths: Iterable[str]) -> int:
        """收下这几份；已经在桌上的不重复加。返回新收了几份。"""
        added = 0
        for raw in paths:
            path = str(raw)
            if not path or self.has_material(path):
                continue
            self._materials.append(path)
            added += 1
        return added

    def remove_material(self, path: str) -> bool:
        """把这一份从桌上移出去。移走了才算真删对（返回 False 表示清单里本来就没它）。

        移走的那份，它身上学到的笔记跟着一起没（D21）；桌子收空，学到的整摊作废——
        判的是"清单空不空"这个状态，不是老师按了哪个键（D32）。
        """
        keep = [item for item in self._materials if not same_file(item, path)]
        if len(keep) == len(self._materials):
            return False
        self._materials = keep
        # 移走的那份连同「读过它」的整份笔记一起失效：哪怕笔记挂在别的主讲件上，
        # 只要它把这轮删掉的文件算进来源，就不能留着继续喂模型（B1/B4）。
        self._drop_note(path)
        self._prepared = None
        self._dirty = bool(keep)
        if not keep:
            self._notes = {}
        return True

    # ---------- 报事实 ----------

    def watch(self, file: str | None, showing: bool = False) -> bool:
        """窗口那边报来：开着哪份、在不在放映。返回是否换了一节课。

        打开/切换文件＝老师最后一次动作指向它，所以它成为当前。
        关掉窗口（file 为空）不改变当前——切出去看备注、关掉重开，都还在同一份上。
        """
        opened = file or None
        presenting = opened if (showing and opened) else None
        showing = bool(showing) and opened is not None
        # 一秒几十帧都会报一次同样的事实：没变就直接返回，别碰文件系统
        if opened == self._file and presenting == self._presented and showing == self._showing:
            return False
        switched = bool(
            presenting
            and self._presented
            and not same_file(presenting, self._presented)
        )
        if presenting:
            self._presented = presenting
        if switched:
            self._leave()
        if presenting:
            self._current, self._source = presenting, intake.SOURCE_SHOW
        elif (
            opened
            and opened != self._file
            and not (self._suppressed and same_file(opened, self._suppressed))
        ):
            # 只是打开/切换编辑窗口：最后动作是它，当前跟着走；删掉的那份除外
            self._current, self._source = opened, intake.SOURCE_EDIT
        self._file = opened
        self._showing = showing
        self._prune_orphan_notes()
        return switched

    def _prune_orphan_notes(self) -> None:
        """清掉已经不属于「这一摊」的笔记（B6 补存放映期笔记后也要守住边界）。

        笔记只能挂在桌上仍在的某份、当前这份、或文件夹上；来源也只许是
        桌上/当前/窗口里的文件。删掉或换走之后，旧笔记不能再留在账上。
        """
        def allowed(raw: str) -> bool:
            if any(same_file(raw, item) for item in self._materials):
                return True
            if self._file and same_file(raw, self._file):
                return True
            return bool(self._current and same_file(raw, self._current))

        if not self._materials:
            return
        for anchor, note in list(self._notes.items()):
            if not os.path.isdir(str(anchor)):
                orphan = (
                    not any(same_file(anchor, item) for item in self._materials)
                    and not (self._current and same_file(anchor, self._current))
                )
                if orphan:
                    self._notes.pop(anchor, None)
                    continue
            stale_source = False
            for item in note.sources:
                raw = item.get("path") or os.path.join(
                    str(note.folder or ""), str(item.get("name") or "")
                )
                if raw and not allowed(str(raw)):
                    stale_source = True
                    break
            if stale_source:
                self._notes.pop(anchor, None)

    def pin(self, path: str | None) -> bool:
        """老师点标签/右键定的当前：定的不是现在这份，就算换课。

        正在放映时屏幕那份是页码锚点，任何"设当前"都不许把它换掉。
        """
        if self.locked:
            return False
        path = path or None
        switched = bool(
            path and self._current and not same_file(path, self._current)
        )
        if switched or (path and not self._current):
            self._leave()
        if path:
            # 老师又亲手定了这份（哪怕就是刚删的那份）：删除的记号作废
            self._suppressed = None
        self._current = path
        self._source = intake.SOURCE_PICKED if path else intake.SOURCE_NONE
        self._prune_orphan_notes()
        return switched

    def drop_deck(self, path: str | None = None) -> None:
        """老师把当前这份从这一课里移除了：它不再是当前，编辑窗口开着也不算。

        正在放映时不走这条路（屏幕那份是页码锚点）；这里再挡一次，
        保证"放映锁"只有一条规则，不靠调用方自觉。
        """
        if self.locked:
            return
        target = path or self._current or self._prepared
        if target:
            self._suppressed = target
        if not target or not self._current or same_file(self._current, target):
            self._current, self._source = None, intake.SOURCE_NONE
        self._prepared = None
        self._page = None
        if target:
            self._drop_note(target)
        if self._current is None:
            self.clear_loaded()
        self._prune_orphan_notes()

    def mark_prepared(self, path: str | None, note: PrepNote | None = None) -> None:
        """备课跑完了：记下备的是哪份，并把这份笔记存进这一摊。

        备课是后台活，不是老师的手：老师已经点/开了另一份，就不许把当前抢回
        主讲件（B5）；正在放映时只记笔记，不抢屏幕那份（B6，笔记也不能吞）。
        只有当前空着时才让备好的主讲件顶上。
        """
        path = path or None
        self._store_note(path, note)
        if path:
            self._prepared = path
        if self.locked:
            self._prune_orphan_notes()
            return
        if path and self._current is None:
            self._current, self._source = path, intake.SOURCE_PICKED
        if path:
            # 备好了一份真课本：之前删掉的那份不再压着编辑窗口
            self._suppressed = None
        self._prune_orphan_notes()

    def _store_note(self, path: str | None, note: PrepNote | None) -> None:
        """笔记挂在它自己的主讲件上（没有主讲件就挂文件夹）——不是挂在"当前"上。

        这样老师切回上一份，那份笔记还在；移走那份文件，笔记跟着走。
        """
        if note is None:
            return
        anchor = note.main_file or note.folder or path
        if anchor:
            self._notes[anchor] = note

    def set_page(self, number: int | None) -> None:
        self._page = number

    def begin_loading(self, path: str | None, *, keep_old: bool = False) -> None:
        """开始挂当前这份。同路径或同池换跟页文件时，旧内容继续顶用。"""
        path = path or None
        self._loading = path is not None
        if path is None:
            self._status = "empty"
            self._loaded_path = None
            self._loaded_version = None
            self._loaded_lesson = None
            return
        if keep_old and self._loaded_lesson is not None:
            self._status = "ready"
            return
        same = bool(
            self._loaded_lesson is not None
            and self._loaded_path
            and same_file(path, self._loaded_path)
        )
        if same:
            self._status = "ready"
            return
        self._status = "loading"
        self._loaded_path = path
        self._loaded_version = None
        self._loaded_lesson = None

    def mark_loaded(
        self, path: str | None, version: tuple[int, int, float] | None,
        lesson: object | None,
    ) -> None:
        """内容挂好了：状态、路径、版本、对象一次写齐。

        删过资料后，直到新内容真的挂好/读挂之前，「刚变了」的门都得关着；
        否则备课先完成、新挂载还要等下一帧，中间会放进一次通用问答。
        """
        self._loaded_path = path
        self._loaded_version = version
        self._loaded_lesson = lesson
        self._status = "ready" if path and lesson is not None else "empty"
        self._loading = False
        self._dirty = False

    def mark_failed(self, path: str | None) -> None:
        """这份没读上来。

        同一份文件重读失败时，旧内容还能继续顶；切到另一份坏文件时，不能把
        上一份的内容记成新当前已备好——状态如实落到 failed，问答层可保留同池资料。
        """
        self._loading = False
        self._dirty = False
        same_loaded = (
            self._loaded_lesson is not None
            and (
                not path
                or (
                    self._loaded_path is not None
                    and same_file(self._loaded_path, path)
                )
            )
        )
        if same_loaded:
            self._status = "ready"
            return
        self._status = "failed"
        self._loaded_path = path or None
        self._loaded_version = None
        self._loaded_lesson = None

    def set_preparing(self, value: bool) -> None:
        self._preparing = bool(value)

    def ask_gate(self) -> str | None:
        """提问前的唯一门：None＝可以问；否则是给老师的一句提示。

        刚删过资料、还没按新清单重备好：旧内容一律不许再拿去答（B1/B4）。
        当前这份读不上（老格式 .ppt 之类）时**放行**：语音那头已退回通用问答，
        再挡就是把课外问题也堵死了（审查问题 6）。老师该知道这一轮没带文件，
        那句话由 `failed_notice` 给，不在这里拦。
        """
        if self._dirty and self._materials:
            return "资料刚变了，我重新看一下，等一下再问"
        if self._current is None:
            return None
        if self._status == "ready" and self._loaded_lesson is not None:
            return None
        if self._loading or self._status == "loading":
            return "这份还在读，等一下再问"
        if self._status == "failed":
            return None
        return "这份还没读上，先打开或拖入文件"

    def failed_notice(self) -> str:
        """当前这份读不上、但提问已放行时该提醒的那句；没事返回空串。"""
        if self._current is None or self._status != "failed":
            return ""
        name = os.path.basename(self._current)
        return f"《{name}》读不上，这一轮不带它答；另存为 pptx 再打开就能按页答"

    def clear_loaded(self) -> None:
        self._loaded_path = None
        self._loaded_version = None
        self._loaded_lesson = None
        self._status = "empty"
        self._loading = False

    def forget_current(self) -> None:
        """把"学到的"那一份忘掉：笔记、页码、装载散掉，**桌面清单一个字不动**。

        `/重来` 走这条——老师要的是重读这一份，不是把桌上的资料一起收走（D-3）。
        窗口事实（开着哪份、在不在放映）是外部真相：窗口里那份仍是当前，
        否则重读回来会没有页码锚点（B9）。
        """
        target = self._current or self._prepared
        self._leave()
        if self._file:
            self._current = self._file
            self._source = intake.SOURCE_SHOW if self._showing else intake.SOURCE_EDIT
        else:
            self._current, self._source = None, intake.SOURCE_NONE
        if target:
            self._drop_note(target)
        self.clear_loaded()

    def clear_materials_dirty(self) -> None:
        """重备失败/取消：不再拿「刚变了」一直挡着老师提问。"""
        self._dirty = False

    # ---------- 内部 ----------

    def _drop_note(self, path: str | None) -> None:
        """这份文件不在桌上了／要重读了：它身上的笔记跟着清掉。

        挂在别的主讲件名下、但来源里读过这份的笔记也一起清——不然删掉的文件
        还会留在旧笔记里被下一次挂载读到（B1）。
        """
        if not path:
            return
        stale: list[str] = []
        for anchor, note in self._notes.items():
            if same_file(anchor, path):
                stale.append(anchor)
                continue
            for item in note.sources:
                raw = item.get("path") or os.path.join(
                    str(note.folder or ""), str(item.get("name") or "")
                )
                if raw and same_file(str(raw), path):
                    stale.append(anchor)
                    break
        for anchor in stale:
            self._notes.pop(anchor, None)
        if self._prepared and same_file(self._prepared, path):
            self._prepared = None

    def _leave(self) -> None:
        """上一位下课：这一课的页码、删除记号散掉，当前由调用方重新指定。

        桌面清单不在这里散：换看的哪份只是整理桌面，不产生边界事件（D20）。
        笔记也不在这里散：它挂在文件身上，文件还在桌上它就还在（`_notes`）。
        """
        self._prepared = None
        self._page = None
        self._suppressed = None
