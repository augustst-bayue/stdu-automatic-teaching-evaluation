import argparse
import ctypes
import random
import re
import sys
import time

import psutil
from pywinauto import Desktop, mouse
from pywinauto.keyboard import send_keys


DEFAULT_COMMENTS = [
    "老师教学认真负责，课堂讲解清晰，收获很大！",
    "老师备课充分，授课生动，感谢老师的付出！",
    "课程内容充实，老师讲解细致，学习体验很好。",
    "老师态度和蔼，答疑耐心，课堂氛围融洽。",
    "老师教学经验丰富，重点突出，深受同学欢迎。",
    "老师讲课思路清晰，认真负责，课堂氛围很好。",
    "本课程安排合理，老师讲解到位，收获颇多。",
    "老师知识渊博，授课生动有趣，学习兴趣浓厚。",
    "老师注重互动，答疑及时，学习体验良好。",
    "感谢老师一学期的辛勤付出，课程很有意义。",
    "老师授课条理清楚，重点难点讲解透彻，很有帮助。",
    "课堂教学氛围轻松活跃，老师耐心细致，非常喜欢。",
]

BROWSER_PROCESS_NAMES = {"chrome.exe", "msedge.exe", "helium.exe"}

DEFAULT_POSITIVE_OPTIONS = [
    "最满意", "非常满意", "十分满意", "很满意", "满意",
    "优秀", "优",
    "良好", "良",
    "很好", "好",
    "A+", "A",
    "同意",
]
DEFAULT_NEGATIVE_OPTIONS = ["无", "没有", "否"]
NEGATION_MARKERS = ("不", "否", "没", "差")

# 评价页面上固定的控件 AutomationId。
COMMENT_EDIT_IDS = ("js_py",)
SUBMIT_BUTTON_IDS = ("btn_xspj_tj",)
OK_BUTTON_IDS = ("btn_ok",)
MODAL_IDS = ("successModal",)


def clean_text(value: str) -> str:
    """清除网页文本中的 &nbsp; 并去除首尾空白。"""
    return (value or "").replace("\xa0", " ").strip()


def is_negative_option(name: str) -> bool:
    return any(m in name for m in NEGATION_MARKERS)


def get_browser_pids():
    pids = set()
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            if (proc.info["name"] or "").lower() in BROWSER_PROCESS_NAMES:
                pids.add(proc.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return pids


def get_target_window(title_pattern: str):
    target_pids = get_browser_pids()
    if not target_pids:
        raise RuntimeError("未检测到 Chrome / Edge / Helium 浏览器进程，请先启动浏览器。")

    desktop = Desktop(backend="uia")
    for w in desktop.windows():
        try:
            if w.process_id() in target_pids and re.search(title_pattern, w.window_text()):
                return w
        except Exception:
            continue

    raise RuntimeError(
        f"未找到标题匹配“{title_pattern}”的 Chrome / Edge / Helium 窗口。"
    )


def get_document(window):
    docs = window.descendants(control_type="Document")
    if not docs:
        raise RuntimeError(
            "当前窗口未找到网页文档（Document）元素，页面可能尚未加载完成，请稍后重试。"
        )
    return docs[0]


def get_help_text(elem) -> str:
    try:
        return elem.element_info.help_text or ""
    except Exception:
        return ""


def elem_rect(elem):
    try:
        return elem.rectangle()
    except Exception:
        return None


def scroll_into_view(elem, wait: float = 0.25) -> bool:
    try:
        elem.iface_scroll_item.ScrollIntoView()
        time.sleep(wait)
        return True
    except Exception:
        return False


def scroll_to_top(doc, timeout: float = 3.0) -> bool:
    """将页面滚动至顶部，便于点击左侧教学班列表。"""
    try:
        scroll = doc.iface_scroll
        # UIA 的参数顺序是 (横向百分比, 纵向百分比)，-1 表示该方向不滚动。
        scroll.SetScrollPercent(-1, 0)
    except Exception:
        return False

    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.15)
        try:
            pct = scroll.CurrentVerticalScrollPercent
            if pct is None or pct < 1:
                return True
        except Exception:
            return False
    return False


def get_summary_text(doc) -> str:
    for e in doc.descendants(control_type="Text"):
        try:
            text = clean_text(e.window_text())
            if "可评价教学班" in text:
                return text
        except Exception:
            continue
    return ""


def get_counts(doc):
    """解析（保存、提交、未评）门次。"""
    text = get_summary_text(doc)
    m = re.search(
        r"保存\s*(\d+)\s*门次.*?提交\s*(\d+)\s*门次.*?未评\s*(\d+)\s*门次",
        text,
    )
    if m:
        return tuple(int(x) for x in m.groups())
    return None


def get_pager_state(doc):
    """返回（当前页、总页数）。"""
    for g in doc.descendants(control_type="Group"):
        try:
            text = clean_text(g.window_text())
            m = re.search(r"(\d+)\s*共\s*(\d+)\s*页", text)
            if m:
                return int(m.group(1)), int(m.group(2))
        except Exception:
            continue
    return None, None


def get_eval_rows(doc):
    """读取左侧教学班列表。

    返回列表，每项包含 row（行控件）、aid、status、teacher、course、class。
    """
    grids = []
    for g in doc.descendants(control_type="DataGrid"):
        try:
            if g.automation_id() == "tempGrid":
                grids.append(g)
        except Exception:
            continue
    if not grids:
        raise RuntimeError("未找到教学班列表控件（DataGrid tempGrid）。")

    rows = []
    for row in grids[-1].children(control_type="DataItem"):
        try:
            cells = row.children(control_type="DataItem")
            if len(cells) < 5:
                continue
            names = [clean_text(c.window_text()) for c in cells[:5]]
            if not any(names):
                continue
            status, teacher, course, class_name, _hours = names
            if not teacher:
                continue
            rows.append(
                {
                    "row": row,
                    "aid": row.automation_id(),
                    "status": status,
                    "teacher": teacher,
                    "course": course,
                    "class": class_name,
                }
            )
        except Exception:
            continue
    return rows


def get_rows_signature(doc):
    return tuple(
        (r["teacher"], r["course"], r["class"]) for r in get_eval_rows(doc)
    )


def click_pager(doc, target, aid: str, expect_page: int, timeout: float = 12.0):
    """点击翻页控件并等待页面加载完成。"""
    target.set_focus()
    time.sleep(0.15)

    group = None
    for g in doc.descendants(control_type="Group"):
        try:
            if g.automation_id() == aid:
                group = g
                break
        except Exception:
            continue
    if group is None:
        raise RuntimeError(f"未找到翻页控件 {aid}。")

    try:
        prev_signature = get_rows_signature(doc)
    except Exception:
        prev_signature = None

    scroll_into_view(group, wait=0.4)
    rect = group.rectangle()
    if rect.width() <= 0 or rect.height() <= 0:
        raise RuntimeError(f"翻页控件 {aid} 尚未完成渲染。")

    mouse.click(coords=((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2))

    deadline = time.time() + timeout
    changed_at = None
    page_ok = False
    while time.time() < deadline:
        time.sleep(0.25)
        current, _total = get_pager_state(doc)
        if current != expect_page:
            continue
        page_ok = True
        if changed_at is None:
            changed_at = time.time()
        if prev_signature is not None:
            try:
                if get_rows_signature(doc) != prev_signature:
                    break
            except Exception:
                pass
        # 页面列表可能恰好相同，稍等片刻后仍然接受。
        if changed_at and time.time() - changed_at > 1.5:
            break

    if not page_ok:
        raise RuntimeError(f"点击翻页控件 {aid} 后，未能切换至第 {expect_page} 页。")
    time.sleep(0.4)


def get_teacher_name(doc) -> str:
    texts = doc.descendants(control_type="Text")
    for i, e in enumerate(texts):
        try:
            text = clean_text(e.window_text())
        except Exception:
            continue
        if "评价教师" not in text:
            continue
        for nxt in texts[i + 1:i + 6]:
            try:
                name = clean_text(nxt.window_text())
            except Exception:
                continue
            if name:
                return name
    return ""


def get_current_course_line(doc) -> str:
    for e in doc.descendants(control_type="Text"):
        try:
            text = clean_text(e.window_text())
            if text.startswith("当前评价课程为"):
                return text
        except Exception:
            continue
    return ""


def find_comment_edit(doc, debug=False):
    """定位评语输入框。

    1) 优先使用固定 AutomationId（js_py）。
    2) 其次按 Name / HelpText / AutomationId 关键词匹配。
    3) 再兜底：选面积最大的多行 Edit。
    4) 最后取最后一个 Edit。
    """
    edits = doc.descendants(control_type="Edit")
    if debug:
        print(f"页面共检测到 {len(edits)} 个 Edit 控件：")
        for i, e in enumerate(edits, 1):
            r = elem_rect(e)
            rect_s = f"{r.width()}x{r.height()} @ ({r.left},{r.top})" if r else "?"
            print(
                f"  [{i}] name={e.window_text()!r} "
                f"auto_id={e.automation_id()!r} "
                f"class={e.class_name()!r} rect={rect_s}"
            )

    if not edits:
        raise RuntimeError("页面中未找到任何 Edit 控件。")

    by_id = [e for e in edits if e.automation_id() in COMMENT_EDIT_IDS]
    if by_id:
        chosen = by_id[-1]
        if debug:
            print(f"按 AutomationId 选中评语框：{chosen.automation_id()!r}")
        return chosen

    keyword_re = re.compile(r"请输入评语|评语|意见和建议|4-500|500|200")
    matched = []
    for e in edits:
        texts = [
            e.window_text() or "",
            get_help_text(e) or "",
            e.automation_id() or "",
        ]
        combined = " ".join(texts)
        if keyword_re.search(combined):
            matched.append(e)

    if matched:
        chosen = matched[-1]
        if debug:
            print(f"按关键词匹配到评语框：name={chosen.window_text()!r}")
        return chosen

    scored = []
    for e in edits:
        r = elem_rect(e)
        if not r:
            continue
        height = r.height()
        area = r.width() * r.height()
        score = area + (height * 10000 if height > 60 else 0)
        scored.append((score, area, e))

    if scored:
        scored.sort(key=lambda x: x[0], reverse=True)
        chosen = scored[0][2]
        if debug:
            print(f"按面积/高度兜底选择评语框：name={chosen.window_text()!r}")
        return chosen

    return edits[-1]


def set_clipboard_text(text: str):
    """通过 Win32 API 写入 Unicode 剪贴板。"""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]

    GMEM_MOVEABLE = 0x0002
    CF_UNICODETEXT = 13

    user32.OpenClipboard(None)
    try:
        user32.EmptyClipboard()
        data = (text + "\0").encode("utf-16-le")
        h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        ptr = kernel32.GlobalLock(h_mem)
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(h_mem)
        user32.SetClipboardData(CF_UNICODETEXT, h_mem)
    finally:
        user32.CloseClipboard()


def write_comment(comment_edit, comment: str, force_paste=False):
    scroll_into_view(comment_edit, wait=0.3)

    actual = ""
    if not force_paste:
        try:
            comment_edit.iface_value.SetValue(comment)
            time.sleep(0.4)
            actual = comment_edit.iface_value.CurrentValue or ""
        except Exception:
            actual = ""

    if force_paste or actual != comment:
        try:
            comment_edit.set_focus()
        except Exception:
            pass
        time.sleep(0.15)
        set_clipboard_text(comment)
        send_keys("^a")
        send_keys("^v")
        time.sleep(0.4)
        try:
            actual = comment_edit.iface_value.CurrentValue or ""
        except Exception:
            actual = ""

    if actual != comment:
        raise RuntimeError(
            f"评语写入校验不一致：期望 {len(comment)} 字，实际 {len(actual)} 字。"
        )
    return actual


def pick_preferred(names, positive_options, negative_options):
    stripped = [clean_text(n) for n in names]

    for opt in positive_options:
        if opt in stripped:
            i = stripped.index(opt)
            return names[i], f"positive-exact({opt})"

    for opt in negative_options:
        if opt in stripped:
            i = stripped.index(opt)
            return names[i], f"negative-exact({opt})"

    for opt in positive_options:
        for i, s in enumerate(stripped):
            if opt in s and not is_negative_option(s):
                return names[i], f"positive-substring({opt})"

    for opt in negative_options:
        for i, s in enumerate(stripped):
            if opt in s:
                return names[i], f"negative-substring({opt})"

    return None, "no-match"


def find_radio_groups(doc):
    radios = doc.descendants(control_type="RadioButton")
    if not radios:
        raise RuntimeError("页面中未找到任何单选按钮。")

    groups = {}
    for radio in radios:
        try:
            parent = radio.parent()
            key = tuple(parent.element_info.runtime_id) if parent else ("__root__",)
        except Exception:
            key = ("__root__",)
        groups.setdefault(key, []).append(radio)
    return list(groups.values())


def select_radio_options(doc, positive_options, negative_options, debug=False):
    groups = find_radio_groups(doc)
    selected_ok = 0
    unmatched_groups = []

    for idx, group in enumerate(groups, 1):
        names = [clean_text(r.window_text()) for r in group]
        if debug:
            print(f"  第 {idx} 组选项：{names}")

        chosen, reason = pick_preferred(names, positive_options, negative_options)
        if chosen is None:
            unmatched_groups.append((idx, names))
            continue

        target = next(r for r, n in zip(group, names) if n == clean_text(chosen))
        selection = target.iface_selection_item
        if not selection.CurrentIsSelected:
            selection.Select()
            time.sleep(0.08)

        if selection.CurrentIsSelected:
            selected_ok += 1
            if debug:
                print(f"  第 {idx} 组已选择“{clean_text(chosen)}”（{reason}）")
        else:
            print(f"  第 {idx} 组选项“{clean_text(chosen)}”设置失败。")

    if unmatched_groups:
        details = "\n".join(
            f"  第 {idx} 组：{' / '.join(names)}"
            for idx, names in unmatched_groups
        )
        raise RuntimeError(
            f"共有 {len(unmatched_groups)} 个单选组未匹配到可用选项，无法提交：\n{details}"
        )

    print(f"单选组设置完成：{selected_ok} / {len(groups)}")
    return len(groups), selected_ok


def find_submit_button(doc, debug=False):
    """查找“提交”按钮，优先使用页面固定的 AutomationId。"""
    buttons = doc.descendants(control_type="Button")
    for b in buttons:
        try:
            if b.automation_id() in SUBMIT_BUTTON_IDS:
                return b
        except Exception:
            continue

    patterns = ("提交",)
    candidates = []
    seen_ids = set()
    for ctrl_type in ("Button", "Hyperlink", "SplitButton", "Custom"):
        try:
            ctrls = doc.descendants(control_type=ctrl_type)
        except Exception:
            continue
        for c in ctrls:
            try:
                rid = tuple(c.element_info.runtime_id)
                if rid in seen_ids:
                    continue
                seen_ids.add(rid)
            except Exception:
                pass

            try:
                name = clean_text(c.window_text())
                if not name:
                    try:
                        name = clean_text(c.element_info.name)
                    except Exception:
                        name = ""
                if not name:
                    continue
                if debug:
                    print(f"  候选按钮 [{ctrl_type}] name={name!r} "
                          f"auto_id={c.automation_id()!r}")
                if any(p in name for p in patterns):
                    candidates.append((name, c))
            except Exception:
                continue

    if not candidates:
        return None
    for name, c in candidates:
        if name in ("提交", "提交评语", "提交评价"):
            return c
    return candidates[0][1]


def click_submit(target, doc, debug=False):
    """点击“提交”按钮。

    页面为提交按钮绑定了反自动化校验：仅当触发真实的 mouseenter 事件时，
    按钮才会被设置 data("enter") 标记；点击处理函数会校验该标记，缺失时
    将直接提示并返回。因此不能直接 Invoke / JS .click()，必须先模拟真实
    鼠标移入。
    """
    btn = find_submit_button(doc, debug=debug)
    if btn is None:
        raise RuntimeError("未找到“提交”按钮。")

    target.set_focus()
    time.sleep(0.15)
    scroll_into_view(btn, wait=0.35)

    try:
        rect = btn.rectangle()
    except Exception as e:
        raise RuntimeError(f"无法获取“提交”按钮的位置：{e}")
    if rect.width() <= 0 or rect.height() <= 0:
        raise RuntimeError("“提交”按钮尺寸为 0，可能尚未完成渲染。")

    cx = (rect.left + rect.right) // 2
    cy = (rect.top + rect.bottom) // 2
    if debug:
        print(
            f"“提交”按钮位置：({rect.left},{rect.top})-({rect.right},{rect.bottom})，"
            f"中心=({cx},{cy})"
        )

    # 先移至按钮外部，再移入按钮，确保 mouseenter 事件被触发。
    outside_x = rect.left - 40
    mouse.move(coords=(outside_x, cy))
    time.sleep(0.12)
    mouse.move(coords=(cx, cy))
    time.sleep(0.15)
    mouse.move(coords=(cx + 3, cy))
    time.sleep(0.18)
    mouse.move(coords=(cx, cy))
    time.sleep(0.35)

    if debug:
        print("已触发 mouseenter，正在点击“提交”按钮……")
    btn.click_input()
    print("已点击“提交”按钮。")


def find_modal(target):
    try:
        modals = [
            w for w in target.descendants(control_type="Window")
            if w.automation_id() in MODAL_IDS
        ]
        if modals:
            return modals[-1]
    except Exception:
        pass
    return None


def wait_for_modal_and_close(target, timeout: float = 15.0):
    """等待提交结果弹窗，读取提示文字并点击“确定”。"""
    modal = None
    deadline = time.time() + timeout
    while time.time() < deadline:
        modal = find_modal(target)
        if modal is not None:
            break
        time.sleep(0.2)

    if modal is None:
        raise RuntimeError("点击提交后未出现结果提示窗口。")

    parts = []
    try:
        for e in modal.descendants(control_type="Text"):
            try:
                t = clean_text(e.window_text())
                if t:
                    parts.append(t)
            except Exception:
                continue
    except Exception:
        pass
    if not any("成功" in p for p in parts):
        # 兜底：在整页 Text 中查找成功提示（弹窗文字可能不在 modal 子树内）。
        try:
            for e in target.descendants(control_type="Text"):
                try:
                    t = clean_text(e.window_text())
                    if t and "成功" in t:
                        parts.append(t)
                except Exception:
                    continue
        except Exception:
            pass

    ok_buttons = []
    try:
        ok_buttons = [
            b for b in modal.descendants(control_type="Button")
            if b.automation_id() in OK_BUTTON_IDS
        ]
    except Exception:
        pass
    if not ok_buttons:
        try:
            ok_buttons = [
                b for b in target.descendants(control_type="Button")
                if b.automation_id() in OK_BUTTON_IDS
            ]
        except Exception:
            pass
    if not ok_buttons:
        raise RuntimeError("结果提示窗口未找到“确定”按钮。")

    target.set_focus()
    time.sleep(0.15)
    try:
        ok_buttons[0].click_input()
    except Exception:
        try:
            ok_buttons[0].iface_invoke.Invoke()
        except Exception as e:
            raise RuntimeError(f"无法关闭结果提示窗口：{e}")

    deadline = time.time() + 6.0
    while time.time() < deadline:
        time.sleep(0.15)
        if find_modal(target) is None:
            break

    message = " ".join(parts)
    return message


def load_evaluation(target, doc, info, timeout: float = 12.0):
    """点击左侧待评价行，并等待右侧加载出对应教师的评价表。"""
    target.set_focus()
    time.sleep(0.15)
    scroll_to_top(doc)

    cell = info["row"].children(control_type="DataItem")[0]
    scroll_into_view(cell, wait=0.15)

    rect = cell.rectangle()
    doc_rect = doc.rectangle()
    if rect.top < doc_rect.top or rect.bottom > doc_rect.bottom:
        # 行被滚动出可视区时，重新滚回顶部并重试一次。
        scroll_to_top(doc)
        time.sleep(0.3)
        rect = cell.rectangle()

    click_x = rect.left + 40
    click_y = (rect.top + rect.bottom) // 2
    mouse.click(coords=(click_x, click_y))
    time.sleep(0.55)

    deadline = time.time() + timeout
    last_teacher = ""
    while time.time() < deadline:
        try:
            last_teacher = get_teacher_name(doc)
            has_comment_edit = any(
                e.automation_id() in COMMENT_EDIT_IDS
                for e in doc.descendants(control_type="Edit")
            )
            has_submit = find_submit_button(doc) is not None
            if last_teacher == info["teacher"] and has_comment_edit and has_submit:
                return
        except Exception:
            pass
        time.sleep(0.2)

    raise RuntimeError(
        f"点击教学班后未加载出教师 {info['teacher']} 的评价页面"
        f"（当前显示：{last_teacher or '未知'}）。"
    )


def wait_for_submitted(doc, info, before_counts, timeout: float = 15.0):
    """等待列表刷新为“提交”状态。"""
    deadline = time.time() + timeout
    key = (info["teacher"], info["course"], info["class"])
    while time.time() < deadline:
        time.sleep(0.25)
        try:
            rows = get_eval_rows(doc)
        except Exception:
            continue
        matches = [
            r for r in rows
            if (r["teacher"], r["course"], r["class"]) == key
        ]
        counts = get_counts(doc)
        row_ok = bool(matches) and all(r["status"] == "提交" for r in matches)
        count_ok = True
        if before_counts and counts:
            count_ok = counts[1] > before_counts[1]
        if row_ok and count_ok:
            return counts
    raise RuntimeError(
        f"提交 {info['teacher']} 的《{info['course']}》后，列表状态未更新为“提交”。"
    )


def process_evaluation(target, doc, info, args, positive_options, negative_options):
    """填写并提交一个教学班的评价，成功后返回。"""
    print(
        f"\n>>> 开始处理：{info['teacher']} | {info['course']} | "
        f"{info['class']} | 当前状态：{info['status']}"
    )

    # 每次加载前记录提交门次，用于确认提交成功后列表已刷新。
    before_counts = get_counts(doc)

    load_evaluation(target, doc, info)
    print(f"    已加载评价页：{get_current_course_line(doc)[:80]}")

    select_radio_options(doc, positive_options, negative_options, debug=args.debug)

    if args.comment is None:
        comment = random.choice(DEFAULT_COMMENTS)
        print(f"    随机选用评语：{comment}")
    else:
        comment = args.comment

    comment_edit = find_comment_edit(doc, debug=args.debug)
    actual = write_comment(comment_edit, comment, force_paste=args.paste)
    print(f"    评语已写入，共 {len(actual)} 字。")

    if not args.submit:
        print("    已完成填写（--no-submit，未点击提交）。")
        return False

    click_submit(target, doc, debug=args.debug)
    message = wait_for_modal_and_close(target)
    print(f"    提交结果：{message or '(无文字提示)'}")
    if "成功" not in message:
        raise RuntimeError(f"提交未成功，页面提示：{message or '(无文字提示)'}")

    counts = wait_for_submitted(doc, info, before_counts)
    if counts:
        print(
            f"    提交成功。当前统计：保存 {counts[0]} 门次，"
            f"提交 {counts[1]} 门次，未评 {counts[2]} 门次。"
        )
    else:
        print("    提交成功。")
    return True


def main():
    parser = argparse.ArgumentParser(
        description="学生评价页面自动填写工具（默认自动完成全部未提交的评价）"
    )
    parser.add_argument("--title-pattern", default="学生评价")
    parser.add_argument(
        "--comment",
        default=None,
        help="自定义评语；未指定时每次从内置正面评语列表中随机选取一条",
    )
    parser.add_argument("--positive", default=",".join(DEFAULT_POSITIVE_OPTIONS))
    parser.add_argument("--negative", default=",".join(DEFAULT_NEGATIVE_OPTIONS))
    parser.add_argument("--paste", action="store_true", help="强制通过剪贴板粘贴输入评语")
    parser.add_argument(
        "--submit", dest="submit", action="store_true",
        help="填写完成后点击“提交”按钮（默认）",
    )
    parser.add_argument(
        "--no-submit", dest="submit", action="store_false",
        help="仅填写第一个待评价教学班，不点击提交，也不翻页",
    )
    parser.add_argument(
        "--limit", type=int, default=0,
        help="本次最多处理 N 个教学班；0 表示处理全部待评价教学班",
    )
    parser.set_defaults(submit=True)
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()

    positive_options = [s.strip() for s in args.positive.split(",") if s.strip()]
    negative_options = [s.strip() for s in args.negative.split(",") if s.strip()]

    if args.comment is not None:
        comment = args.comment
        if not comment.strip():
            raise ValueError("评语不能为空。")
        if not (4 <= len(comment) <= 500):
            raise ValueError(f"评语长度应为 4-500 字，当前为 {len(comment)} 字。")
        if len(comment) > 200:
            print(
                f"提示：当前评语 {len(comment)} 字，页面标题标注“字数在200字以内”，"
                "请确认是否超限。"
            )

    win = get_target_window(args.title_pattern)
    print(f"目标窗口：{win.window_text()}（PID {win.process_id()}）")

    # 先最大化窗口，保证列表与表单完整显示、坐标定位稳定
    try:
        win.maximize()
        time.sleep(0.4)
    except Exception as e:
        print(f"窗口最大化失败：{e}")

    win.set_focus()
    time.sleep(0.25)

    doc = get_document(win)
    current, total_pages = get_pager_state(doc)
    if current is None:
        raise RuntimeError("未读取到分页信息，页面可能尚未加载完成。")

    # 从第一页开始处理，避免遗漏任何待评价教学班。
    if current != 1:
        print(f"当前位于第 {current} 页，正在切换至第 1 页……")
        click_pager(doc, win, "first_pager", 1)

    summary = get_summary_text(doc)
    counts = get_counts(doc)
    print(f"页面统计：{summary or '(未读取到)'}")

    processed = 0
    def submit_one(info):
        nonlocal processed
        ok = process_evaluation(
            win, doc, info, args, positive_options, negative_options
        )
        if ok:
            processed += 1
            print(f"    累计已提交 {processed} 个教学班。")
            if args.limit and processed >= args.limit:
                print(f"已达到 --limit {args.limit}，停止处理。")
                return "limit"
        return "ok"

    page = 1
    while True:
        cur, total = get_pager_state(doc)
        print(f"\n===== 第 {cur} / {total} 页 =====")

        while True:
            rows = get_eval_rows(doc)
            pending = [r for r in rows if r["status"] != "提交"]
            if not pending:
                print("本页无待评价教学班。")
                break

            info = pending[0]
            if args.submit:
                result = submit_one(info)
                if result == "limit":
                    return
            else:
                # --no-submit：仅填写第一个待评价教学班，然后结束。
                process_evaluation(
                    win, doc, info, args, positive_options, negative_options
                )
                return

        cur, total = get_pager_state(doc)
        if cur is None:
            raise RuntimeError("翻页后未读取到分页信息。")
        if cur >= total:
            break
        print(f"正在切换至第 {cur + 1} 页……")
        click_pager(doc, win, "next_pager", cur + 1)
        page += 1

    print("全部处理完成。")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"错误：{e}", file=sys.stderr)
        sys.exit(1)