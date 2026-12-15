"""目录浏览：把"选目录"限制在飞牛授权给本应用的路径内。

授权来源：
  1. 应用设置 → 授权目录（TRIM_DATA_ACCESSIBLE_PATHS，冒号分隔）
  2. 应用自己的 home 目录
  3. 当前配置里已经在用的目录

任何越界（..、绝对路径逃逸、符号链接指向外部）都会被拒绝。
"""

import os


class BrowseError(Exception):
    pass


def volume_roots():
    """探测 /vol1../vol12 作为浏览入口。

    它们只是"导航起点"，不是授权依据——能不能读仍由内核 ACL 决定。
    没有它们的话，用户刚授权的目录在进程重启前根本无从进入。
    """
    return ["/vol%d" % i for i in range(1, 13) if os.path.isdir("/vol%d" % i)]


class Browser(object):
    def __init__(self, candidates):
        self._roots = []
        self._notes = []
        seen = set()
        for item in candidates:
            item = (item or "").strip()
            if not item:
                continue
            if not os.path.isabs(item):
                self._notes.append("忽略非绝对路径：%s" % item)
                continue
            real = os.path.realpath(item)
            if not os.path.isdir(real):
                self._notes.append("路径不可用：%s" % item)
                continue
            if real in seen:
                continue
            seen.add(real)
            self._roots.append(real)
        self._roots.sort()

    def set_candidates(self, candidates):
        """重建根列表。授权目录变化时要能就地刷新，不必重启进程。"""
        rebuilt = Browser(candidates)
        self._roots = rebuilt._roots
        self._notes = rebuilt._notes
        return self

    # ---------------------------------------------------------------- 基本属性

    def roots(self):
        return list(self._roots)

    def notes(self):
        return list(self._notes)

    # ---------------------------------------------------------------- 路径校验

    @staticmethod
    def _within(path, root):
        """按目录边界比较，避免 /vol1/share 放行 /vol1/share-other。"""
        if path == root:
            return True
        return path.startswith(root.rstrip(os.sep) + os.sep)

    def resolve(self, path):
        if not (path or "").strip():
            raise BrowseError("路径为空")
        if not os.path.isabs(path):
            raise BrowseError("只接受绝对路径")
        # realpath 会消掉 .. 并解引用符号链接，越界在下一步暴露。
        real = os.path.realpath(path)
        if not os.path.exists(real):
            raise BrowseError("路径不存在或不可访问")
        for root in self._roots:
            if self._within(real, root):
                return real
        raise BrowseError("该路径不在应用被授权的目录内，请到「应用设置 → 授权目录」添加")

    # ---------------------------------------------------------------- 列表

    def listing(self, path, max_entries=3000):
        result = {"roots": self.roots(), "notes": self.notes(),
                  "path": "", "parent": "", "entries": [], "truncated": False}
        if not (path or "").strip():
            return result

        real = self.resolve(path)
        if not os.path.isdir(real):
            raise BrowseError("不是目录")

        result["path"] = real
        parent = os.path.dirname(real)
        if parent and parent != real:
            try:
                self.resolve(parent)
                result["parent"] = parent
            except BrowseError:
                pass

        entries = []
        try:
            with os.scandir(real) as it:
                for entry in it:
                    if len(entries) >= max_entries:
                        result["truncated"] = True
                        break
                    try:
                        st = entry.stat(follow_symlinks=False)
                        size, mtime = st.st_size, int(st.st_mtime)
                    except OSError:
                        size, mtime = 0, 0
                    entries.append({
                        "name": entry.name,
                        "dir": entry.is_dir(follow_symlinks=False),
                        "size": size,
                        "mtime": mtime,
                    })
        except PermissionError:
            # 典型场景：目录已授权但包用户没有读权限。必须说清楚，不能显示空目录。
            raise BrowseError("没有读取权限：请确认该目录已在「应用设置 → 授权目录」中授权给本应用")
        except OSError as exc:
            raise BrowseError("读取目录失败：%s" % exc)

        entries.sort(key=lambda e: (not e["dir"], e["name"].lower()))
        result["entries"] = entries
        return result
