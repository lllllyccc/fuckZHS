import os
import re
import json
import argparse
import requests
import platform
from functools import partial
from contextlib import suppress
from fucker import Fucker
from logger import logger
from ObjDict import ObjDict
from utils import showImage, cookie_jar_to_list
from utils import getConfigPath, getRealPath, versionCmp
import sys
import traceback

# 修复：控制台编码为 cp936 时，平台视频标题里的零宽字符（U+200C 之类）会让 print 抛
# UnicodeEncodeError，异常冒到顶层直接把进程带走（看起来就是扫码后闪退）。无法编码的字符改成替换。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except Exception:
        pass


def _pauseClose():
    """有终端（双击运行）就等一次回车，别让窗口一闪而过"""
    try:
        if sys.stdin and sys.stdin.isatty():
            input("\n*按回车关闭窗口…")
    except Exception:
        pass


def _excepthook(exc_type, exc, tb):
    traceback.print_exception(exc_type, exc, tb)
    _pauseClose()


# 未捕获异常的兜底：先打印完整 traceback，再留住窗口（原来会直接关掉，看不出问题）
sys.excepthook = _excepthook


def done(msg: str = "", code: int = 0):
    """统一收尾：打印状态 -> 留窗 -> 退出"""
    if msg:
        print(f"\n{msg}（退出码 {code}）", flush=True)
    _pauseClose()
    sys.exit(code)

DEFAULT_CONFIG = {
    "username": "",
    "password": "",
    "qrlogin": True,
    "save_cookies": True,
    "proxies": {},
    "logLevel": "INFO",
    "tree_view": True,
    "progressbar_view": True,
    "qr_extra": {
        "show_in_terminal": None,
        "ensure_unicode": False
    },
    "image_path":"",
    "pushplus": {
        "enable": False,
        "token": ""
    },
    "bark":{
        "enable": False,
        "token": "https://example.com/xxxxxxxxx"
    },
    "config_version": "1.4.0",
    "ai": {
        "enabled": True,
        "use_zhidao_ai": True,
        "openai": {
            "api_base": "https://api.openai.com",
            "api_key": "sk-",
            "model_name": "claude-3-5-sonnet-20240620"
        },
        "ppt_processing": {
            "provide_to_ai": False,
            "moonShot": {
                "base_url": "https://api.moonshot.cn/v1",
                "api_key": "sk-",
                "delete_after_convert": True
            }
        },
        "use_stream": True
    }
}
# get config or create one if not exist
if os.path.isfile(getConfigPath()):
    with open(getConfigPath(), 'r+', encoding="UTF-8") as f:
        # 不指定编码格式会导致config中可能存在的中文字符乱码
        config = ObjDict(json.load(f), default=None)
        if "config_version" not in config:
            config.config_version = "1.0.0"
        if versionCmp(config.config_version, DEFAULT_CONFIG["config_version"]) < 0:
            new = ObjDict(DEFAULT_CONFIG, default=None)
            if versionCmp(config.config_version, "1.0.1") < 0:
                config.pop("qr_extra", None)
            if versionCmp(config.config_version, "1.3.0") < 0:
                pushplus = config.pop("push", {})
                new.pushplus.update(pushplus)
            config.pop("config_version", None)
            new.update(config)
            config = new
            f.seek(0)
            json.dump(config, f, indent=4)
            f.truncate()
            print("****Config file updated****")
else:
    config = ObjDict(DEFAULT_CONFIG, default=None)
    with open(getConfigPath(), 'w') as f:
        json.dump(config, f, indent=4)

# parse arguments
parser = argparse.ArgumentParser(prog="ZHS Fucker")
parser.add_argument("-c", "--course", type=str, nargs="+",
                    help="CourseId or recruitAndCourseId, can be found in URL")
parser.add_argument("-v", "--videos", type=str, nargs="+",
                    help="Video IDs(fileId in URL, or, videoId found in API response")
parser.add_argument("-u", "--username", type=str,
                    help="if not set anywhere, will be prompted")
parser.add_argument("-p", "--password", type=str,
                    help="If not set anywhere, will be prompted. Be careful, it will be stored in history")
parser.add_argument("-s", "--speed", type=float,
                    help="Video Play Speed, default value is maximum speed found on site")
parser.add_argument("-t", "--threshold", type=float,
                    help="完成阈值（占视频总时长的比例）：不传或 1 = 100%%（平台口径，默认）；"
                         ">1 = 强制重刷（已学过的视频也重刷）；刷完一律回读平台确认，不信本地进度")
parser.add_argument("-l", "--limit", type=int, default=0,
                    help="Time Limit (in minutes, 0 for no limit), default is 0")
parser.add_argument("-q", "--qrlogin", action="store_true",
                    help="Use QR Login")
parser.add_argument("-d", "--debug", action="store_true", help="Debug Mode")
parser.add_argument("-f", "--fetch", action="store_true",
                    help="Fetch new course list")
parser.add_argument("--show_in_terminal",
                    action="store_true", help="Show QR in terminal")
parser.add_argument("--proxy", type=str,
                    help="Proxy Config, e.g: http://127.0.0.1:8080")
parser.add_argument("--tree_view", type=bool,
                    help="print the tree progress view of the course")
parser.add_argument("--progressbar_view", type=bool,
                    help="print the progressbar view of the course")
parser.add_argument("--image_path", type=str,
                    help="Image save path, default is empty (do not save)")
parser.add_argument("-ai", "--aicourse", type=str, nargs=2,
                    metavar=('COURSE_ID', 'CLASS_ID'),
                    help="AI Course ID and CLASS ID to fuck aiCourse")

parser.add_argument("--noexam", type=bool,
                    help="Disable AI exam")

parser.add_argument("-ag", "--agent", type=str, nargs="+",
                    help="智能体课程 courseId（URL 里 agent-course-full/<courseId>），可传多个")
parser.add_argument("--agent-all", action="store_true",
                    help="刷当前账号下所有智能体课程")
parser.add_argument("--agent-cookie", type=str,
                    help="cloudapi.polymas.com 的 Cookie 头，或 \"@agent_cookie.txt\"；不填就走 SSO")
parser.add_argument("--agent-list", action="store_true",
                    help="只列智能体课堂，不上报")
parser.add_argument("--agent-duration", type=int, default=0,
                    help="每个智能体课堂补报的学习时长（秒），默认 0 不补")
parser.add_argument("--agent-duration-chunk", type=int, default=5,
                    help="单次时长上报秒数，默认 5（前端口径）")
parser.add_argument("--agent-delay", type=float, default=0.35,
                    help="逐页上报间隔（秒），默认 0.35")
parser.add_argument("--agent-concurrency", type=int, default=1,
                    help="并发上报页数，默认 1")
parser.add_argument("--agent-force", action="store_true",
                    help="已学过的页也重新上报")
parser.add_argument("--agent-relogin", action="store_true",
                    help="忽略本地缓存的 polymas Cookie，强制重新 SSO")

parser.add_argument("--cheat", action="store_true",
                    help="欺骗式刷课：不真实播放，直接伪造学时/页标记")
parser.add_argument("--cheat-ratio", type=float, default=None,
                    help="固定倍数（给了就所有视频一个值）；不给则按 --cheat-ratio-min/max 随机")
parser.add_argument("--cheat-ratio-min", type=float, default=1.0,
                    help="随机倍数下限，默认 1.0（=视频总长）")
parser.add_argument("--cheat-ratio-max", type=float, default=1.5,
                    help="随机倍数上限，默认 1.5（实测服务端硬上限 5.0）")
parser.add_argument("--cheat-chunk", type=int, default=600,
                    help="单次上报增量秒数，默认 600（实测 >1200 会被静默丢弃）")
parser.add_argument("--cheat-delay", type=float, default=0.4,
                    help="两次上报间隔秒数，默认 0.4")

args = parser.parse_args()

# ---- 交互菜单：双击/无参数时让你选"用哪种方式刷" ----
def _menu(parent):
    """返回 (mode, extra)；mode: play/cheat/agent/fetch/quit"""
    print("\n========== fuckZHS 03 请选择 ==========", flush=True)
    print("  1) 真播放刷课（播放视频并上报，默认）", flush=True)
    print("  2) 伪造学时（不播放，按 1.0~1.5 倍随机补）", flush=True)
    print("  3) 智能体课程（逐页标记已学）", flush=True)
    print("  4) 只拉课程清单（写 execution.json）", flush=True)
    print("  5) 退出", flush=True)
    try:
        raw = input("输入编号 [1]: ").strip() or "1"
    except EOFError:
        return "quit", {}
    if raw == "2":
        try:
            rng = input("倍数区间 [1.0-1.5]: ").strip()
        except EOFError:
            rng = ""
        lo, hi = 1.0, 1.5
        if rng:
            with suppress(Exception):
                a, b = rng.replace("~", "-").split("-")
                lo, hi = float(a), float(b)
            if lo > hi:
                lo, hi = hi, lo
        return "cheat", {"ratio_min": lo, "ratio_max": hi}
    if raw == "3":
        try:
            how = input("刷全部智能体课程？[Y/n] ").strip().lower()
        except EOFError:
            how = ""
        cid = ""
        if how in ("n", "no"):
            try:
                cid = input("智能体课程 courseId（留空=仍然全部）: ").strip()
            except EOFError:
                cid = ""
        try:
            mins = input("补学习时长（分钟，回车=不补）: ").strip()
        except EOFError:
            mins = ""
        dur = 0
        with suppress(Exception):
            dur = int(float(mins) * 60) if mins else 0
        return "agent", {"course_id": cid, "duration": dur}
    if raw == "4":
        return "fetch", {}
    if raw in ("5", "q", "quit", "exit"):
        return "quit", {}
    return "play", {}


_auto_menu = (os.environ.get("FUCKZHS_FORCE_MENU") == "1" or (sys.stdin and sys.stdin.isatty())) and not any([
    args.course, args.videos, args.fetch, args.cheat, args.agent, args.agent_all,
    args.aicourse, args.agent_list,
])
if _auto_menu:
    _mode, _extra = _menu(parser)
    if _mode == "quit":
        done("*已退出")
    if _mode == "cheat":
        args.cheat = True
        args.cheat_ratio_min = _extra["ratio_min"]
        args.cheat_ratio_max = _extra["ratio_max"]
        print(f"*模式：伪造学时（{_extra['ratio_min']}~{_extra['ratio_max']} 倍随机）", flush=True)
    elif _mode == "agent":
        if _extra.get("course_id"):
            args.agent = [_extra["course_id"]]
        else:
            args.agent_all = True
        args.agent_duration = int(_extra.get("duration") or 0)
        print(f"*模式：智能体课程（补时长 {args.agent_duration}s）", flush=True)
    elif _mode == "fetch":
        args.fetch = True
        print("*模式：只拉课程清单", flush=True)
    else:
        print("*模式：真播放刷课", flush=True)


course = args.course
username = args.username or config.username
password = args.password or config.password
qrlogin = args.qrlogin or config.qrlogin or True  # Force enabled for v2.3.*
save_cookies = config.save_cookies or False
qr_extra = config.qr_extra or ObjDict(default=None)
show_in_terminal = args.show_in_terminal or config.qr_extra.show_in_terminal
tree_view = args.tree_view or config.tree_view
progressbar_view = args.progressbar_view or config.progressbar_view
image_path = args.image_path or config.image_path
if show_in_terminal is None:
    # Defaults to terminal in Windows
    show_in_terminal = platform.system() == "Windows"
ensure_unicode = qr_extra.ensure_unicode or False
logger.setLevel("DEBUG" if args.debug else (config.logLevel or "WARNING"))
proxies = config.proxies or {}
pushplus_token = config.pushplus.enable and config.pushplus.token or ""
bark_token = config.bark.enable and config.bark.token or ""

if logger.getLevel() == "DEBUG":
    print("*****************************\n" +
          "DEBUG MODE ENABLED\n" +
          "SENSITIVE DATA WILL BE LOGGED\n" +
          "*****************************\n")

if args.proxy:  # parse proxy
    match args.proxy.lower().split("://"):
        case ["http" | "https", proxy]:
            proxies["http"] = args.proxy
            proxies["https"] = args.proxy
        case ["socks5", proxy]:
            proxies["socks5"] = args.proxy
        case ["all", proxy]:
            proxies["http"] = args.proxy
            proxies["https"] = args.proxy
            proxies["socks5"] = args.proxy
        case [schema]:
            done(f"*Unsupported proxy type: {schema}", 1)

# check update
with open(getRealPath("meta.json"), "r") as f:
    try:  # some exceptions won't be caught by 'with'
        m = ObjDict(json.load(f))
        url = f"https://raw.githubusercontent.com/{m.author}/fuckZHS/{m.branch}/meta.json"
        r = ObjDict(requests.get(url, proxies=proxies, timeout=5).json())
        current = m.version
        latest = r.version
        if versionCmp(current, latest) < 0:
            print("*********************************\n" +
                  f"New version available: {latest}\n" +
                  f"Current version: {current}\n" +
                  "*********************************\n")
    except Exception:
        print("*Failed to check update\n")

# ---- 智能体课程(cloudapi.polymas.com)参数 ----
agent_cookie = args.agent_cookie or (config.get("agent_course") or {}).get("cookie", "") or os.environ.get("ZHS_AGENT_COOKIE", "")
if not agent_cookie and os.path.isfile(getRealPath("agent_cookie.txt")):
    agent_cookie = "@agent_cookie.txt"

# create an instance, now we are talking... or fucking
fucker = Fucker(proxies=proxies, speed=args.speed, end_thre=args.threshold, limit=args.limit,
                pushplus_token=pushplus_token, bark_token=bark_token, tree_view=tree_view, progressbar_view=progressbar_view, image_path=image_path,
                agent_cookie=agent_cookie, agent_duration=args.agent_duration, agent_delay=args.agent_delay,
                agent_concurrency=args.agent_concurrency, agent_force=args.agent_force,
                agent_duration_chunk=args.agent_duration_chunk)

cookies_path = getRealPath("./cookies.json")
cookies_loaded = False
if save_cookies and os.path.exists(cookies_path):
    with open(cookies_path, 'r') as f:
        raw = f.read() or '{}'
        cookies = json.loads(raw)
    # 修复：原来整个搬运包在一个 suppress 里，共享课列表只要 401（很常见）就把
    # 「用已存 cookies」整段放弃 → 明明存了 cookies.json 还每次都要重新扫码。
    # 现在：cookies 解析成功 + 校内课列表探活成功 = 直接复用；预热 context 失败只告警。
    try:
        fucker.cookies = cookies
        alive = True
        try:
            fucker.getHikeList()
        except Exception as e:
            alive = False
            logger.warning(f"saved cookies seem expired: {e}")
        if alive:
            with suppress(Exception):
                ls = fucker.getZhidaoList()
                if ls:
                    fucker.getZhidaoContext(ls[-1].secret)
            with suppress(Exception):
                ls = fucker.getHikeList()
                if ls:
                    fucker.getHikeContext(ls[-1].courseId)
            with suppress(Exception):
                fucker.getZhidaoAiList()
            print("Successfully recovered from saved cookies\n")
            cookies_loaded = True
    except Exception as e:
        print(f"*保存的 cookies 不可用，需要重新扫码：{e}")


# first you need to login to get cookies
if not cookies_loaded:
    try:
        if qrlogin:
            callback = partial(
                showImage, show_in_terminal=show_in_terminal, ensure_unicode=ensure_unicode)
            fucker.login(use_qr=True, qr_callback=callback)
        else:
            fucker.login(username, password)
        print("Login Successful\n")
        if save_cookies:
            with open(cookies_path, 'w') as f:
                json.dump(cookie_jar_to_list(fucker.cookies), f,
                          indent=2, ensure_ascii=False)
    except Exception as e:
        print(e)
        done("*登录失败", 1)

# ---- 智能体课程：登录态可用后执行 ----
if args.agent or args.agent_all:
    try:
        if agent_cookie:
            fucker.setAgentCookie(agent_cookie)
            auth_src = "explicit-cookie"
        else:
            auth_src = fucker.ensureAgentAuth(refresh=args.agent_relogin)
        print(f"*agent auth via {auth_src}, account {fucker.agentAccountKey()}\n", flush=True)
    except Exception as e:
        done(f"*智能体课程登录态不可用: {e}（可用 --agent-cookie \"@agent_cookie.txt\" 兜底）", 1)
    for agent_course_id in (args.agent or []):
        try:
            if args.agent_list:
                classes = fucker.getAgentClassList(agent_course_id)
                print(f"course {agent_course_id}: {len(classes)} agent classes", flush=True)
                for i, c in enumerate(classes, start=1):
                    print(f"  {i:>3}. {c.get('className')}  classId={c.get('classId')} "
                          f"bizId={c.get('bizId')}  progress={c.get('learningProgress')}", flush=True)
            else:
                fucker.fuckAgentCourse(agent_course_id)
        except Exception as e:
            logger.exception(e)
            print(f"Error when fucking agent course {agent_course_id}:\n{e}", flush=True)
    if args.agent_all:
        try:
            fucker.fuckAgentAll()
        except Exception as e:
            logger.exception(e)
            print(f"Error when fucking all agent courses:\n{e}", flush=True)
    done("*智能体课程处理完成")

# you can add cookies manually by setting cookies property of a Fucker instance
# notice that cookies of zhihuishu.com expires if you login again in somewhere else
# fucker.cookies = {}

if args.aicourse:
    course_id, class_id = args.aicourse
    try:
        def validate_config(config):
            ai_config = config.get("ai", {})
            
            if not isinstance(ai_config, dict):
                raise ValueError("AI配置不是字典，请检查配置文件")

            if ai_config.get("enabled", False) and ai_config.get("use_zhidao_ai", False):
                validate_openai_config(ai_config.get("openai", {}))
            
            validate_ppt_config(ai_config.get("ppt_processing", {}))

        def validate_openai_config(openai_config):
            if not isinstance(openai_config, dict):
                raise ValueError(f"OpenAI配置不是字典，而是{type(openai_config)}，请检查配置文件")
            
            required_fields = ["api_key", "api_base", "model_name"]
            missing_fields = [field for field in required_fields if not openai_config.get(field)]
            
            if missing_fields:
                raise ValueError(f"OpenAI配置不完整，缺少以下字段：{', '.join(missing_fields)}。请检查配置文件")

        def validate_ppt_config(ppt_config):
            if not isinstance(ppt_config, dict):
                raise ValueError(f"PPT处理配置不是字典，而是{type(ppt_config)}，请检查配置文件")
            
            if ppt_config.get("provide_to_ai", False):
                moonShot_conf = ppt_config.get("moonShot", {})
                required_fields = ["base_url", "api_key"]
                missing_fields = [field for field in required_fields if not moonShot_conf.get(field)]
                
                if missing_fields:
                    raise ValueError(f"PPT处理配置不完整，缺少以下字段：{', '.join(missing_fields)}。请检查配置文件")

        # 使用示例
        try:
            validate_config(config)
        except ValueError as e:
            done(f"配置错误: {e}", 1)

        if args.noexam:
            no_exam = True
        else:
            no_exam = False

        fucker.fuckAiCourse(course_id, class_id, aiConfig=config.ai, no_exam = no_exam)
    except Exception as e:
        logger.exception(e)
        print(f"Error when fucking AI course {course_id}:\n{e}")
    finally:
        done("AI exam finished", 0)


exec_list = getRealPath("execution.json")
# fetch course list
if args.fetch:
    # 修复：共享课/校内课任一列表失败都要把另一份写进 execution.json，别整条命令挂掉
    try:
        zhidao_ids = [{"name": c.courseName, "id": c.secret}
                      for c in fucker.getZhidaoList()]
    except Exception as e:
        logger.exception(e)
        print(f"*共享课列表拿不到，跳过：{e}", flush=True)
        zhidao_ids = []
    try:
        hike_ids = [{"name": c.courseName, "id": str(
            c.courseId)} for c in fucker.getHikeList()]
    except Exception as e:
        logger.exception(e)
        print(f"*校内课列表拿不到，跳过：{e}", flush=True)
        hike_ids = []
    with open(exec_list, "w", encoding="utf-8") as f:
        json.dump(zhidao_ids + hike_ids, f, indent=4, ensure_ascii=False)
    print(f"*已写入 {len(zhidao_ids + hike_ids)} 门课程到 {exec_list}", flush=True)
    done("*课程清单已更新")

def _listCourses():
    """拉当前账号的课程清单 -> [(来源, id, 名称), ...]"""
    items = []
    try:
        for c in fucker.getZhidaoList():
            items.append(("共享", str(c.secret), getattr(c, "courseName", "") or ""))
    except Exception as e:
        print(f"*共享课列表拿不到：{e}", flush=True)
    try:
        for c in fucker.getHikeList():
            items.append(("校内", str(c.courseId), getattr(c, "courseName", "") or ""))
    except Exception as e:
        print(f"*校内课列表拿不到：{e}", flush=True)
    return items


def _pickCourses(items):
    """列清单让用户选：编号可多选，a=全部，q/回车=不刷"""
    print("\n========== 课程清单 ==========", flush=True)
    for i, (src, cid, name) in enumerate(items, 1):
        print(f"  {i:>2}. [{src}] {name}  ({cid})", flush=True)
    print("   a  = 全部刷", flush=True)
    print("   q  = 退出", flush=True)
    try:
        raw = input("\n要刷哪几门课？（编号，空格/逗号分隔）: ").strip()
    except EOFError:
        return []
    if not raw or raw.lower() in ("q", "quit", "exit"):
        return []
    if raw.lower() in ("a", "all", "*"):
        return [cid for _, cid, _ in items]
    picked = []
    for tok in re.split(r"[\s,，、]+", raw):
        if tok.isdigit() and 1 <= int(tok) <= len(items):
            picked.append(items[int(tok) - 1][1])
    return picked


# 修复：没有 -c 时先列课程让你选（原版扫码后直接全刷，没有选择这一步）
if not course and (os.environ.get("FUCKZHS_FORCE_PICK") == "1" or (sys.stdin and sys.stdin.isatty())):
    _items = _listCourses()
    if _items:
        course = _pickCourses(_items)
        if not course:
            done("*没有选择课程，已退出")
    else:
        print("*没拉到课程清单（cookie 可能失效），回退到 execution.json", flush=True)

# get courses from file if not specified
if not course and os.path.isfile(exec_list):
    # 修复：原来按系统默认编码读写（Windows 是 GBK），换编辑器改完再跑会 json 解析失败
    data = None
    for _enc in ("utf-8-sig", "gbk"):
        try:
            with open(exec_list, "r", encoding=_enc) as f:
                data = json.load(f)
            break
        except UnicodeDecodeError:
            continue
        except Exception as e:
            done(f"*Failed to load course list from file: {e}", 1)
    if data is None:
        done("*execution.json 编码认不出来（既非 UTF-8 也非 GBK），请另存为 UTF-8", 1)
    try:
        course = [str(c["id"]) for c in data]
    except Exception as e:
        done(f"*Failed to load course list from file: {e}", 1)
    print(f"*从 execution.json 读到 {len(course)} 门课程（要改课程直接编辑这个文件）", flush=True)

# still not found?
if not course:
    print("*没有指定课程，也没有 execution.json —— 按原版行为：刷账号下全部课程", flush=True)
    print("*只想刷一部分：先 python main.py --fetch，再编辑 execution.json 删掉不想刷的", flush=True)
    fucker.fuckWhatever()
    done()

# auto detect mode
for c in course.copy():
    if args.videos:
        for v in args.videos:
            try:
                fucker.fuckVideo(course_id=c, video_id=v)
                print(f"fucked {v}")
                args.videos.remove(v)
            except Exception:
                pass
    else:
        try:
            if args.cheat:
                if re.match(r".*[a-zA-Z].*", str(c)):
                    fucker.cheatZhidaoCourse(str(c), ratio=args.cheat_ratio,
                                             chunk=args.cheat_chunk, delay=args.cheat_delay,
                                             ratio_min=args.cheat_ratio_min, ratio_max=args.cheat_ratio_max)
                else:
                    fucker.cheatHikeCourse(str(c), ratio=args.cheat_ratio,
                                           chunk=args.cheat_chunk, delay=args.cheat_delay,
                                           ratio_min=args.cheat_ratio_min, ratio_max=args.cheat_ratio_max)
            else:
                fucker.fuckCourse(course_id=c)
            course.remove(c)
        except Exception as e:
            logger.exception(e)
            print(f"Error when fucking course {c}:\n{e}")
if args.videos:
    print(f"*the following videos are not fucked: {args.videos}")

# use fuckCourse method to fuck the entire course
# fucker.fuckCourse(course_id="")

# or if you want to fuck a video, use fuckVideo method
# fucker.fuckVideo(course_id="", file_id="")

# check the source code or README to find more info

done("*全部任务结束")
