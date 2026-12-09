#!/usr/bin/env python3
"""Панели для ИИ на Маке. Один файл, без библиотек, Python 3.9 и новее.
Запуск: python3 yadro.py            Ссылка для входа: python3 yadro.py --ssylka"""
import base64, calendar, ctypes, fcntl, hashlib, hmac, json, mmap, os, re, secrets, shutil, signal, socket, sqlite3, struct, subprocess, sys, termios
import threading, time, urllib.parse, urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
USER = Path.home()
BASE = Path(os.environ.get("AIP_HOME") or USER / ".ai-paneli")
PANELS = {"okna": "Окна", "yasno": "Ясно", "aeroport": "Аэропорт", "stol": "Стол", "strategiya": "Стратегия",
          "schet": "Счётчик", "zal": "Машинный зал"}
MAX_BODY = 40 * 1024 * 1024
lock = threading.RLock()


class Bad(Exception):
    pass


# ---------- настройки ----------
def load_json(p, default):
    try:
        return json.loads(Path(p).read_text("utf-8"))
    except (OSError, ValueError):
        return default


def save_json(p, data):
    p = Path(p)
    tmp = p.with_name(p.name + "." + secrets.token_hex(4))
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(str(tmp), str(p))


def free_port():
    for p in range(8790, 8850):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", p)):
                return p
    return 8790


def setup():
    BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(str(BASE), 0o700)
    (BASE / "zadachi").mkdir(exist_ok=True)
    c = load_json(BASE / "nastroiki.json", {})
    d = {"port": c.get("port") or free_port(), "key": secrets.token_urlsafe(24), "mac_key": secrets.token_urlsafe(24),
         "panels": list(PANELS), "hosts": [], "fleet": [], "awake": False, "parallel": 6, "plan": [],
         "work": str(USER / "AI-работа"), "subs": {"claude": 0, "gpt": 0, "kimi": 0}, "rate": 0}
    changed = False
    for k, v in d.items():
        if k not in c:
            c[k] = v
            changed = True
    if changed:
        save_json(BASE / "nastroiki.json", c)
    return c


CFG = {}


def save_cfg():
    with lock:
        save_json(BASE / "nastroiki.json", CFG)


# ---------- помощники: Claude, GPT (Codex), Kimi ----------
PATHS = [str(USER / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin", str(USER / ".kimi-code/bin"),
         str(USER / ".npm-global/bin"), "/Applications/Codex.app/Contents/Resources",
         "/Applications/ChatGPT.app/Contents/Resources", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
AGENTS = {"claude": ("Claude", "claude"), "gpt": ("GPT", "codex"), "kimi": ("Kimi", "kimi")}


def child_env():
    e = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "AIP_", "CODEX_", "KIMI_"))}
    e["PATH"] = ":".join(PATHS)
    e.setdefault("LANG", "ru_RU.UTF-8")
    return e


def find_bin(agent):
    return shutil.which(AGENTS[agent][1], path=":".join(PATHS))


_ver = {}


def agents_info():
    out = []
    for a, (name, _) in AGENTS.items():
        b = find_bin(a)
        if b and _ver.get(a, ("",))[0] != b:
            try:
                t = subprocess.run([b, "--version"], capture_output=True, text=True, timeout=15, env=child_env()).stdout
                m = re.search(r"\d+\.\d+[\w.\-]*", t)
                _ver[a] = (b, m.group(0) if m else "")
            except (OSError, subprocess.SubprocessError):
                _ver[a] = (b, "")
        out.append({"id": a, "name": name, "ok": bool(b), "ver": _ver[a][1] if b else ""})
    return out


def sandbox_profile(folder, write):
    """Kimi в режиме одной команды ни о чём не спрашивает, поэтому писать ему разрешаем только в папку задачи."""
    q = lambda p: json.dumps(os.path.realpath(str(p)), ensure_ascii=False)
    ok = [USER / ".kimi-code", "/private/tmp", "/private/var/folders", "/dev"] + ([folder] if write else [])
    return "(version 1)(allow default)(deny file-write*)(allow file-write* %s)" % " ".join("(subpath %s)" % q(p) for p in ok)


def command(agent, t, text):
    b, write, sid = find_bin(agent), t["mode"] != "read", t.get("sid")
    if agent == "claude":
        web = "WebSearch,WebFetch"
        pm = {"read": "dontAsk", "files": "acceptEdits", "auto": "auto"}[t["mode"]]
        c = [b, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--replay-user-messages", "--include-partial-messages",
             "--permission-mode", pm, "--allowedTools", web]
        if t["mode"] != "read":
            c += ["--permission-prompt-tool", "stdio"]  # вопросы и разрешения приходят сюда, отвечает человек из панели
        if t["mode"] == "read":
            c += ["--strict-mcp-config", "--tools", "Read,Glob,Grep," + web]
        elif not t.get("own"):
            c += ["--strict-mcp-config", "--tools", "Read,Write,Edit,Glob,Grep,Bash,AskUserQuestion," + web]
        if t.get("model"):
            c += ["--model", t["model"]]
        if t.get("effort"):
            c += ["--effort", t["effort"]]
        if sid:
            c += ["--resume", sid] + (["--fork-session"] if t.get("fork") else [])
        return c, ""
    if agent == "gpt":
        c = [b, "exec", "--json", "--skip-git-repo-check", "-s", "workspace-write" if write else "read-only"]
        if t.get("model"):
            c += ["-m", t["model"]]
        if t.get("effort"):
            c += ["-c", 'model_reasoning_effort="%s"' % {"max": "xhigh"}.get(t["effort"], t["effort"])]
        return c + (["resume", sid, "-"] if sid else ["-"]), text
    c = ["/usr/bin/sandbox-exec", "-p", sandbox_profile(t["dir"], write), b, "-p", text, "--output-format", "stream-json"]
    if t.get("model"):
        c += ["-m", t["model"]]
    return c + (["-S", sid] if sid else []), ""


TOOL = {"Write": "Пишет файл", "Edit": "Правит файл", "Read": "Читает", "Bash": "Выполняет", "Shell": "Выполняет",
        "WebSearch": "Ищет в интернете", "WebFetch": "Открывает страницу", "Glob": "Ищет файлы", "Grep": "Ищет в файлах",
        "SearchWeb": "Ищет в интернете", "FetchURL": "Открывает страницу"}


def tool_line(name, a):
    if not isinstance(a, dict):
        a = {}
    v = a.get("file_path") or a.get("path") or a.get("command") or a.get("query") or a.get("url") or a.get("pattern") or ""
    v = str(v)
    if name in ("Write", "Edit", "Read"):
        v = v.rsplit("/", 1)[-1]
    return (TOOL.get(name, name) + " " + v).strip()[:400]


def patch_lines(r):
    """Что Claude изменил в файле: строки вида « было», «-убрал», «+добавил»."""
    if not isinstance(r, dict) or not r.get("filePath") or not isinstance(r.get("structuredPatch"), list):
        return None
    out = []
    for h in r["structuredPatch"]:
        out += ["@%s" % h.get("newStart", 1)] + [str(x) for x in h.get("lines") or []]
    if not out and r.get("type") == "create":
        out = ["@1"] + ["+" + x for x in str(r.get("content") or "").rstrip("\n").split("\n")]
    return (r["filePath"] + "\n" + "\n".join(x[:600] for x in out[:900]))[:58000] if out else None


def parse(agent, o, t):
    """Строка программы -> список (вид, текст). Виды: say ответ, do действие, dif правка файла, err ошибка."""
    ev = []
    if agent == "claude":
        if o.get("session_id"):
            if o["session_id"] != t.get("sid"):
                t.pop("fork", None)
            t["sid"] = o["session_id"]
        k = o.get("type")
        if k == "user":
            d = patch_lines(o.get("tool_use_result"))
            return [("dif", d)] if d else ev
        if o.get("parent_tool_use_id"):
            return ev
        if k == "stream_event":
            e = o.get("event") or {}
            if e.get("type") == "message_start":
                t["part"] = ""
            elif (e.get("delta") or {}).get("type") == "text_delta":
                t["part"] = (t.get("part") or "") + e["delta"].get("text", "")
        elif k == "system" and o.get("subtype") == "init":
            t["used"] = o.get("model")
            if t.get("own") and o.get("slash_commands"):
                save_json(BASE / "komandy.json", o["slash_commands"])
        elif k == "assistant":
            t["part"] = ""
            for c in (o.get("message") or {}).get("content") or []:
                if c.get("type") == "text" and c.get("text", "").strip():
                    ev.append(("say", c["text"]))
                elif c.get("type") == "tool_use" and c.get("name") != "AskUserQuestion":
                    ev.append(("do", tool_line(c.get("name", ""), c.get("input"))))
        elif k == "rate_limit_event":
            w = (o.get("rate_limit_info") or {}).get("unifiedWindows") or {}
            set_limits("claude", [(m, w[n].get("utilization", 0) * 100, w[n].get("resetsAt"))
                                  for n, m in (("five_hour", 300), ("seven_day", 10080)) if isinstance(w.get(n), dict)], time.time())
        elif k == "result" or "total_cost_usd" in o:
            t["usd"] = round(t.get("usd", 0) + (o.get("total_cost_usd") or 0), 4)
            if o.get("is_error"):
                ev.append(("err", str(o.get("result") or o.get("subtype") or "Ошибка Claude")[:2000]))
    elif agent == "gpt":
        k, it = o.get("type"), o.get("item") or {}
        if k == "thread.started":
            t["sid"] = o.get("thread_id")
        elif k == "item.completed" and it.get("type") == "agent_message":
            ev.append(("say", it.get("text", "")))
        elif k == "item.started" and it.get("type") == "command_execution":
            m = re.match(r"^\S*/(?:zsh|bash|sh) -lc (.*)$", it.get("command", ""), re.S)
            ev.append(("do", "Выполняет " + (m.group(1) if m else it.get("command", "")).strip("'\"")[:380]))
        elif k == "item.completed" and it.get("type") == "file_change":
            n = [str(c.get("path", "")).rsplit("/", 1)[-1] for c in it.get("changes") or []]
            ev.append(("do", "Пишет файл " + ", ".join(n)))
        elif k == "item.completed" and it.get("type") == "web_search":
            ev.append(("do", "Ищет в интернете " + str(it.get("query", ""))[:300]))
        elif k == "turn.failed" or k == "error":
            ev.append(("err", str((o.get("error") or {}).get("message") or o.get("message") or "Ошибка GPT")[:2000]))
    else:
        if o.get("role") == "meta":
            if o.get("session_id"):
                t["sid"] = o["session_id"]
        elif o.get("role") == "assistant":
            c = o.get("content")
            if isinstance(c, list):
                c = "\n".join(x.get("text", "") for x in c if isinstance(x, dict))
            if c and c.strip():
                ev.append(("say", c))
            for x in o.get("tool_calls") or []:
                f = x.get("function") or {}
                try:
                    a = json.loads(f.get("arguments") or "{}")
                except ValueError:
                    a = {}
                ev.append(("do", tool_line(f.get("name", ""), a)))
    return ev


# ---------- задачи ----------
TASKS, PROC, STOP = {}, {}, set()
slots = threading.Condition()
busy = 0


def tdir(tid):
    return BASE / "zadachi" / tid


def save_task(t):
    with lock:
        if t["id"] in TASKS:
            save_json(tdir(t["id"]) / "zadacha.json", t)


def add_event(t, kind, text):
    with lock:
        if t["id"] not in TASKS:
            return
        with open(str(tdir(t["id"]) / "hod.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"k": kind, "x": text[:60000], "t": int(time.time())}, ensure_ascii=False) + "\n")
        t["n"] = t.get("n", 0) + 1
        if kind in ("say", "do", "err"):
            t["last"] = text.strip()[:160]


def events(tid, start=0):
    try:
        with open(str(tdir(tid) / "hod.jsonl"), encoding="utf-8") as f:
            return [json.loads(x) for i, x in enumerate(f) if i >= start]
    except OSError:
        return []


def load_tasks():
    for p in (BASE / "zadachi").glob("*/zadacha.json"):
        t = load_json(p, None)
        if t:
            if t["status"] in ("run", "wait"):
                t.update(status="stop", end=int(time.time()))
            TASKS[t["id"]] = t


def save_files(d, files):
    names = []
    for f in files:
        n = re.sub(r"[/\\\x00-\x1f]", "_", str(f.get("name", "файл")))[-120:].lstrip(".") or "файл"
        base, ext = os.path.splitext(n)
        i = 2
        while (d / n).exists():
            n, i = "%s %d%s" % (base, i, ext), i + 1
        (d / n).write_bytes(base64.b64decode(f.get("b64", "")))
        names.append(n)
    return names


def with_files(text, names):
    return text + ("\n\nФайлы для работы лежат в текущей папке: " + ", ".join(names) if names else "")


def cut_title(s, n=90):
    s = s.strip()
    return s if len(s) <= n else (s[:n].rsplit(" ", 1)[0] or s[:n]).rstrip(" ,.:;") + "…"


def open_now(sid):
    """Открыт ли разговор где-то ещё (терминал, приложение Claude). Открыт: пишем в его копию, чтобы не писать вдвоём.
    Не открыт: продолжаем этот же разговор, и в Claude Code он виден целиком, с ответами из панели."""
    try:
        out = subprocess.run(["/bin/ps", "-axww", "-o", "command="], capture_output=True, text=True, timeout=5).stdout
        if re.search(r"(--resume[= ]|-r |--session-id[= ])" + re.escape(sid), out):
            return True
        return time.time() - session_file(sid).stat().st_mtime < 90
    except (OSError, subprocess.SubprocessError, Bad):
        return True


def new_task(agent, text, mode, model, group, files, title, folder="", sid="", effort=""):
    tid = time.strftime("%m%d-%H%M%S-") + secrets.token_hex(2)
    title = cut_title(title or text.strip().split("\n")[0])
    slug = re.sub(r"[^\w\- ]+", "", title, flags=re.U).strip()[:40].strip() or "задача"
    d = Path(folder) if folder else Path(CFG["work"]).expanduser() / ("%s %s %s" % (slug, AGENTS[agent][0], tid[-4:]))
    d.mkdir(parents=True, exist_ok=True)
    names = save_files(d, files)
    t = {"id": tid, "agent": agent, "title": title, "mode": mode, "model": model, "effort": effort, "group": group, "dir": str(d),
         "tok": secrets.token_urlsafe(18), "status": "wait", "start": int(time.time()), "end": 0, "n": 0, "last": "", "own": bool(folder)}
    if sid:
        t.update(sid=sid, fork=open_now(sid))
    tdir(tid).mkdir()
    with lock:
        TASKS[tid] = t
    for k, x in history(sid) if sid else []:
        add_event(t, k, x)
    add_event(t, "me", text)
    save_task(t)
    go(t, with_files(text, names))
    return t


def go(t, text):
    t.update(status="wait", end=0)
    STOP.discard(t["id"])
    threading.Thread(target=run_task, args=(t, text), daemon=True).start()


def kill_group(p, sig):
    try:
        os.killpg(p.pid, sig)
    except OSError:
        pass


def run_task(t, text):
    global busy
    tid = t["id"]
    with slots:
        while busy >= max(1, int(CFG.get("parallel", 4))) and tid not in STOP:
            slots.wait(1)
        if tid in STOP:
            t.update(status="stop", end=int(time.time()))
            save_task(t)
            return
        busy += 1
    try:
        t.update(status="run", start=int(time.time()))
        save_task(t)
        cmd, inp = command(t["agent"], t, text)
        bad, said, raw = False, False, []
        p = subprocess.Popen(cmd, cwd=t["dir"], env=child_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, start_new_session=True)
        talk = t["agent"] == "claude"
        if talk:
            t["sent"] = 0
        PROC[tid] = p
        if tid in STOP:
            kill_group(p, signal.SIGTERM)
        if talk:
            say(t, text)
        else:
            try:
                p.stdin.write(inp.encode("utf-8"))
                p.stdin.close()
            except OSError:
                pass
        for line in p.stdout:
            line = line.decode("utf-8", "replace").strip()
            try:
                o = json.loads(line)
            except ValueError:
                o = None
            if not isinstance(o, dict):
                if line:
                    raw = (raw + [line])[-12:]
                continue
            if talk:
                k = o.get("type")
                if k == "control_request":
                    set_ask(t, o)
                elif k == "control_cancel_request":
                    if (t.get("ask") or {}).get("id") == o.get("request_id"):
                        next_ask(t)
                elif k == "user" and o.get("isReplay"):
                    t["sent"] -= 1
                elif k == "result":
                    with lock:
                        if t["sent"] <= 0:
                            t["sent"] = None  # больше не принимаем: программа сейчас закроется
                            try:
                                p.stdin.close()
                            except OSError:
                                pass
            for kind, x in parse(t["agent"], o, t):
                bad, said = bad or kind == "err", said or kind == "say"
                add_event(t, kind, x)
        code = p.wait()
        if tid in STOP:
            st = "stop"
        elif bad or code or not said:
            st = "err"
            if not bad:
                add_event(t, "err", "\n".join(raw)[-2000:] or "Программа закрылась без ответа (код %s)" % code)
        else:
            st = "ok"
    except Exception as e:  # показать человеку любую причину, а не молчать
        add_event(t, "err", "Не запустилось: %s" % e)
        st = "err"
    finally:
        PROC.pop(tid, None)
        ASK.pop(tid, None)
        t.update(ask=None, sent=None, part="")
        with slots:
            busy -= 1
            slots.notify_all()
    t.update(status=st, end=int(time.time()))
    save_task(t)
    if st == "ok":
        score()


# ---------- разговор с работающим Claude ----------
ASK = {}


def put(t, o):
    p = PROC.get(t["id"])
    if not p or p.stdin.closed:
        raise Bad("Помощник уже закончил, отправьте ещё раз")
    try:
        p.stdin.write((json.dumps(o, ensure_ascii=False) + "\n").encode("utf-8"))
        p.stdin.flush()
    except (OSError, ValueError):
        raise Bad("Помощник уже закончил, отправьте ещё раз")


def say(t, text):
    with lock:
        if t.get("sent") is None:
            raise Bad("Помощник уже заканчивает, отправьте через пару секунд")
        t["sent"] += 1
        put(t, {"type": "user", "message": {"role": "user", "content": text}, "parent_tool_use_id": None, "session_id": ""})


def set_ask(t, o):
    r = o.get("request") or {}
    if r.get("subtype") != "can_use_tool":
        return put(t, {"type": "control_response", "response": {"subtype": "error", "request_id": o.get("request_id"), "error": "не поддерживается"}})
    with lock:
        ASK.setdefault(t["id"], []).append({"id": o["request_id"], "tool": r.get("tool_name", ""), "input": r.get("input") or {}})
        if not t.get("ask"):
            show_ask(t)


def show_ask(t):
    q = ASK.get(t["id"]) or []
    if not q:
        t["ask"] = None
        return
    a, i = q[0], q[0]["input"]
    # показываем целиком: человек должен видеть всё, что разрешает
    w = {"Bash": ("Выполнить команду", i.get("command")), "Write": ("Записать файл", i.get("file_path")), "Edit": ("Изменить файл", i.get("file_path")),
         "Read": ("Прочитать файл", i.get("file_path"))}.get(a["tool"]) or (a["tool"], json.dumps(i, ensure_ascii=False))
    t["ask"] = {"id": a["id"], "what": w[0], "full": str(w[1] or "")[:20000], "why": str(i.get("description") or "")[:300]}
    if a["tool"] == "AskUserQuestion":
        t["ask"].update(what="", q=[{"q": x.get("question", ""), "many": bool(x.get("multiSelect")),
                                     "o": [[y.get("label", ""), y.get("description", "")] for y in x.get("options") or []]} for x in i.get("questions") or []])
    elif a["tool"] == "ExitPlanMode":
        t["ask"].update(what="План готов", why=str(i.get("plan") or "")[:6000])


def next_ask(t):
    with lock:
        if ASK.get(t["id"]):
            ASK[t["id"]].pop(0)
        show_ask(t)


def answer(t, b):
    with lock:
        a = (ASK.get(t["id"]) or [None])[0]
        if not a or a["id"] != b.get("id"):
            raise Bad("На этот вопрос уже ответили")
        i, text = dict(a["input"]), str(b.get("text") or "").strip()
        if a["tool"] == "AskUserQuestion" and b.get("answers"):
            i["answers"] = {str(k): str(v) for k, v in b["answers"].items()}
            r, note = {"behavior": "allow", "updatedInput": i}, "; ".join(i["answers"].values())
        elif b.get("allow") and a["tool"] != "AskUserQuestion":
            r, note = {"behavior": "allow", "updatedInput": i}, "Разрешаю"
        else:
            r, note = {"behavior": "deny", "message": text or "Пользователь не разрешил. Предложи другой способ или спроси."}, text or "Не разрешаю"
        put(t, {"type": "control_response", "response": {"subtype": "success", "request_id": a["id"], "response": r}})
        next_ask(t)
    add_event(t, "me", note)


# ---------- прошлые разговоры Claude Code на этом Маке ----------
def said(o):
    """Строка журнала Claude Code -> (вид, текст) или None"""
    if o.get("type") not in ("user", "assistant") or o.get("isMeta") or o.get("isSidechain") or o.get("isCompactSummary"):
        return None
    c = (o.get("message") or {}).get("content")
    if isinstance(c, list):
        if any(isinstance(x, dict) and x.get("type") == "tool_result" for x in c):
            return None
        c = "\n".join(x.get("text", "") for x in c if isinstance(x, dict) and x.get("type") == "text")
    c = re.sub(r"<(system-reminder|command-\w+|local-command-\w+|ide_\w+)>.*?</\1>", "", c or "", flags=re.S).strip()
    return ("me" if o["type"] == "user" else "say", c) if c and not c.startswith("Caveat:") else None


def lines(p, start, size):
    with open(str(p), "rb") as f:
        f.seek(max(0, start))
        b = f.read(size)
    for l in b.split(b"\n")[1 if start > 0 else 0:]:
        try:
            o = json.loads(l.decode("utf-8", "replace"))
        except ValueError:
            continue
        if isinstance(o, dict):
            yield o


def session_file(sid):
    if not re.match(r"^[0-9a-f\-]{36}$", sid or ""):
        raise Bad("Непонятный номер разговора")
    r = list((USER / ".claude/projects").glob("*/%s.jsonl" % sid))
    if not r:
        raise Bad("Этого разговора больше нет на Маке")
    return r[0]


def history(sid, n=12):
    p = session_file(sid)
    size, w, r = p.stat().st_size, 1500000, []
    while True:  # длинный разговор: в конце может лежать только работа с файлами, читаем дальше назад
        r = [e for e in map(said, lines(p, size - w, w)) if e]
        if len(r) >= n or w >= size or w > 60000000:
            return r[-n:]
        w *= 4


def mention(p, q):
    """Слова вокруг найденного места в переписке (не в технических записях)."""
    for v in {q, q.lower(), q.capitalize(), q.upper()}:
        v = json.dumps(v, ensure_ascii=False)[1:-1].encode()
        try:
            with open(str(p), "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
                i = len(m)
                for _ in range(12):
                    i = m.rfind(v, 0, i)
                    if i < 0:
                        break
                    s, e = m.rfind(b"\n", 0, i) + 1, m.find(b"\n", i)
                    if (e if e > 0 else len(m)) - s < 400000:
                        try:
                            x = said(json.loads(m[s:e if e > 0 else len(m)].decode("utf-8", "replace")))
                        except (ValueError, AttributeError):
                            x = None
                        k = x[1].lower().find(q.lower()) if x else -1
                        if k >= 0:
                            return re.sub(r"\s+", " ", x[1][max(0, k - 40):k + 80]).strip()
                    i = s
                    if i <= 0:
                        break
        except (OSError, ValueError):
            return ""
    return ""


_sess = {}


def session_info(p, st):
    k = str(p)
    if _sess.get(k, (0,))[0] == st.st_mtime:
        return _sess[k][1]
    d = {"sid": p.stem, "title": "", "folder": "", "ts": int(st.st_mtime)}
    first = ""
    for o in list(lines(p, 0, 400000)) + (list(lines(p, st.st_size - 200000, 200000)) if st.st_size > 400000 else []):
        d["folder"] = o.get("cwd") or d["folder"]
        d["title"] = o.get("customTitle") or o.get("aiTitle") or d["title"]
        if not first:
            e = said(o)
            first = e[1] if e and e[0] == "me" else ""
    d["title"] = (d["title"] or first).strip().split("\n")[0][:90]
    _sess[k] = (st.st_mtime, d)
    return d


def sessions(n=30, q=""):
    q = q.lower().strip()
    with lock:
        ours = {t.get("sid") for t in TASKS.values()}
    fs = []
    for p in (USER / ".claude/projects").glob("*/*.jsonl"):
        try:
            fs.append((p.stat(), p))
        except OSError:
            pass
    out, rest = [], []
    for st, p in sorted(fs, key=lambda x: -x[0].st_mtime)[:600 if q else 150]:
        if p.stem in ours:
            continue
        d = session_info(p, st)
        try:
            ok = d["title"] and folder_ok(d["folder"])
        except Bad:
            ok = False
        if ok and (not q or q in (d["title"] + " " + d["folder"]).lower()):
            out.append(dict(d, name=os.path.basename(d["folder"])))
        elif ok:
            rest.append((p, d))
        if len(out) >= n:
            break
    if len(q) > 2:
        end = time.time() + 2.5
        for p, d in rest:
            if len(out) >= n or time.time() > end:
                break
            x = mention(p, q)
            if x:
                out.append(dict(d, name=os.path.basename(d["folder"]), hit=x))
    return out


# ---------- расписание ----------
def now_in(tz):
    """Время владельца: Мак может стоять в другом часовом поясе."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(tz))
    except Exception:
        return datetime.now()


def plan_loop():
    while True:
        time.sleep(15)
        for p in list(CFG["plan"]):
            now = now_in(p.get("tz"))
            day, m = now.strftime("%Y-%m-%d"), now.hour * 60 + now.minute
            h, mm = map(int, p["at"].split(":"))
            if p["on"] and p.get("last") != day and now.weekday() in p["days"] and 0 <= m - h * 60 - mm < 10:
                with lock:
                    p["last"] = day
                    if p.get("once"):
                        p["on"] = False
                    save_cfg()
                try:
                    if p["folder"] and not os.path.isdir(p["folder"]):
                        raise Bad("нет папки " + p["folder"])
                    new_task(p["agent"], p["text"], p["mode"], "", "", [], p["title"], p["folder"])
                except Exception as e:
                    print("расписание:", e, file=sys.stderr)


def plan_set(b):
    if b.get("remove") or "on" in b and len(b) == 2:
        with lock:
            for p in CFG["plan"]:
                if p["id"] == b["id"]:
                    p["on"] = bool(b.get("on"))
            if b.get("remove"):
                CFG["plan"] = [p for p in CFG["plan"] if p["id"] != b["id"]]
            save_cfg()
        return
    text, at = str(b.get("text") or "").strip(), str(b.get("at") or "")
    days = sorted({int(d) for d in b.get("days") or [] if 0 <= int(d) <= 6})
    if not text or not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", at) or not days or b.get("agent") not in AGENTS:
        raise Bad("Заполните задачу, время и дни")
    tz = str(b.get("tz") or "")[:60]
    now = now_in(tz)
    late = now.strftime("%H:%M") >= at
    with lock:
        CFG["plan"] = (CFG["plan"] + [{"id": secrets.token_hex(4), "text": text, "title": (str(b.get("title") or "") or text.split("\n")[0])[:90], "at": at, "days": days,
                                       "agent": b["agent"], "mode": b.get("mode") if b.get("mode") in MODES else "files", "folder": folder_ok(b.get("folder")),
                                       "once": bool(b.get("once")), "on": True, "tz": tz, "last": now.strftime("%Y-%m-%d") if late else ""}])[-60:]
        save_cfg()


# ---------- счёт сделанного (для Норы) ----------
def score(add=1):
    with lock:
        g = load_json(BASE / "igra.json", {"done": 0, "days": {}})
        if add:
            d = now_in(CFG.get("tz")).strftime("%Y-%m-%d")
            g["done"] += 1
            g["days"][d] = g["days"].get(d, 0) + 1
            save_json(BASE / "igra.json", g)
    return g


# ---------- файлы ----------
MODES = ("read", "files", "auto")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
KEEP = ("Desktop", "Documents", "Downloads", "Movies", "Music", "Pictures", "Public", "Applications")


def home_path(rel):
    p = os.path.realpath(os.path.join(str(USER), str(rel or "").strip("/")))
    root = os.path.realpath(str(USER))
    if p != root and not p.startswith(root + os.sep):
        raise Bad("Видны только папки пользователя")
    if any(x.startswith(".") for x in os.path.relpath(p, root).split(os.sep) if x != "."):
        raise Bad("Скрытые папки здесь не видны")
    return p


def folder_ok(f):
    if not f:
        return ""
    p = os.path.realpath(os.path.expanduser(str(f)))
    if not os.path.isdir(p) or not (p + os.sep).startswith(os.path.realpath(str(USER)) + os.sep):
        raise Bad("Нет такой папки: " + str(f))
    return p


def listing(rel):
    p, out = home_path(rel), []
    try:
        names = os.listdir(p)
    except PermissionError:
        raise Bad("macOS не пускает в эту папку. Разрешите доступ на самом Маке: Настройки, Конфиденциальность, Файлы и папки")
    except OSError:
        raise Bad("Нет такой папки")
    for n in names:
        f = os.path.join(p, n)
        if n.startswith(".") or n == "Library" and p == os.path.realpath(str(USER)) or os.path.islink(f):
            continue
        try:
            st = os.stat(f)
        except OSError:
            continue
        out.append({"n": n, "dir": os.path.isdir(f), "size": st.st_size, "ts": int(st.st_mtime)})
    rel = os.path.relpath(p, os.path.realpath(str(USER)))
    return {"path": "" if rel == "." else rel, "full": p, "items": sorted(out, key=lambda x: (not x["dir"], x["n"].lower()))[:1000]}


def save_text(b):
    """Блокнот: сохранить текст, не затирая то, что изменилось, пока файл был открыт."""
    p, d = home_path(b.get("path")), str(b.get("text") or "").encode("utf-8")
    if os.path.isdir(p) or len(d) > 2000000:
        raise Bad("Это не текстовый файл или он больше 2 МБ")
    if os.path.exists(p) and int(os.stat(p).st_mtime) != int(b.get("ts") or 0) and not b.get("force"):
        raise Bad("Файл успел измениться. Откройте его заново")
    with open(p, "wb") as f:
        f.write(d)
    return {"ts": int(os.stat(p).st_mtime)}


def open_text(rel):
    p = home_path(rel)
    if not os.path.isfile(p):
        raise Bad("Нет такого файла")
    if os.path.getsize(p) > 2000000:
        raise Bad("Файл больше 2 МБ, скачайте его")
    with open(p, "rb") as f:
        d = f.read()
    try:
        return {"text": d.decode("utf-8"), "ts": int(os.stat(p).st_mtime)}
    except UnicodeDecodeError:
        raise Bad("Это не текст, скачайте файл")


# ---------- экран Мака ----------
VNC = int(os.environ.get("AIP_VNC") or 5900)
PB = os.environ.get("AIP_PB") or "general"


def screen_on():
    with socket.socket() as s:
        s.settimeout(.5)
        return s.connect_ex(("127.0.0.1", VNC)) == 0


def bridge(ws, vnc):
    """Мост между браузером (WebSocket) и «Общим экраном» macOS на этом же Маке."""
    buf, say_ws = bytearray(), threading.Lock()

    def out(op, d):
        n = len(d)
        h = bytes([128 | op]) + (bytes([n]) if n < 126 else b"\x7e" + struct.pack(">H", n) if n < 65536 else b"\x7f" + struct.pack(">Q", n))
        with say_ws:
            ws.sendall(h + d)

    def down():
        try:
            while True:
                d = vnc.recv(65536)
                if not d:
                    break
                out(2, d)
            out(8, b"")
        except OSError:
            pass
        for s in (ws, vnc):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    threading.Thread(target=down, daemon=True).start()

    def need(n):
        while len(buf) < n:
            d = ws.recv(65536)
            if not d:
                raise OSError("закрыто")
            buf.extend(d)

    try:
        while True:
            need(2)
            op, n, i = buf[0] & 15, buf[1] & 127, 2
            if not buf[1] & 128:
                break
            if n > 125:
                i = 4 if n == 126 else 10
                need(i)
                n = int.from_bytes(buf[2:i], "big")
            if n > 4000000:
                break
            need(i + 4 + n)
            m, d = bytes(buf[i:i + 4]), bytes(buf[i + 4:i + 4 + n])
            del buf[:i + 4 + n]
            d = (int.from_bytes(d, "big") ^ int.from_bytes((m * (n // 4 + 1))[:n], "big")).to_bytes(n, "big") if n else b""
            if op == 8:
                break
            if op == 9:
                out(10, d)
            elif op < 3:
                vnc.sendall(d)
    except OSError:
        pass
    vnc.close()


# ---------- терминал ----------
TERM = {}


class Term:
    def __init__(self, folder, cols, rows, first):
        m, sl = os.openpty()
        self.fd, self.buf, self.start, self.cv, self.alive = m, b"", 0, threading.Condition(), True
        self.size(cols, rows)
        self.p = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--pty"], stdin=sl, stdout=sl, stderr=sl, cwd=folder,
                                  env=dict(child_env(), TERM="xterm-256color", COLORTERM="truecolor", SHELL="/bin/zsh"), start_new_session=True)
        os.close(sl)
        self.id, self.t = secrets.token_hex(6), int(time.time())
        TERM[self.id] = self
        threading.Thread(target=self.read, daemon=True).start()
        if first:
            threading.Timer(1.2, lambda: self.alive and os.write(self.fd, (first + "\r").encode())).start()

    def size(self, c, r):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", max(5, min(200, int(r))), max(20, min(400, int(c))), 0, 0))

    def read(self):
        while True:
            try:
                d = os.read(self.fd, 65536)
            except OSError:
                d = b""
            with self.cv:
                if d:
                    self.buf += d
                    cut = len(self.buf) - 400000
                    if cut > 0:
                        self.buf, self.start = self.buf[cut:], self.start + cut
                else:
                    self.alive = False
                self.cv.notify_all()
            if not d:
                break
        TERM.pop(self.id, None)
        self.p.wait()
        os.close(self.fd)

    def close(self):
        kill_group(self.p, signal.SIGHUP)


# ---------- вход с телефона и других компьютеров через Tailscale ----------
TS_PORT = 8447


def tailscale(*a):
    b = shutil.which("tailscale", path=":".join(PATHS)) or "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    if not os.path.exists(b):
        raise Bad("На этом Маке нет Tailscale. Поставьте его и войдите, потом нажмите ещё раз")
    p = subprocess.Popen([b] + list(a), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=dict(child_env(), TAILSCALE_BE_CLI="1"))
    try:
        return p.communicate(timeout=20)[0], p.returncode
    except subprocess.TimeoutExpired:
        p.kill()
        return p.communicate()[0], 1


def phone(on):
    out, _ = tailscale("status", "--json")
    m = re.search(r'"DNSName":\s*"([\w.\-]+?)\.?"', out[out.find('"Self"'):])
    if '"BackendState": "Running"' not in out or not m:
        raise Bad("Tailscale на этом Маке не включён. Откройте его и войдите")
    host = "%s:%d" % (m.group(1).lower(), TS_PORT)
    if on:
        out, code = tailscale("serve", "--bg", "--https=%d" % TS_PORT, "http://127.0.0.1:%d" % CFG["port"])
        if code:
            u = re.search(r"https://login\.tailscale\.com/\S+", out)
            raise Bad("Один раз разрешите это в Tailscale: " + u.group(0) if u else "Tailscale ответил: " + out.strip()[-300:])
    else:
        tailscale("serve", "--https=%d" % TS_PORT, "off")
    with lock:
        CFG["hosts"] = sorted((set(CFG["hosts"]) | {host}) if on else (set(CFG["hosts"]) - {host}))
        save_cfg()


def phone_link(panel=""):
    h = [x for x in CFG["hosts"] if x.endswith(":%d" % TS_PORT)]
    return "https://%s/%s?k=%s" % (h[0], panel, CFG["key"]) if h else ""


def stop_task(tid):
    STOP.add(tid)
    p = PROC.get(tid)
    if p:
        kill_group(p, signal.SIGTERM)
        threading.Timer(5, lambda: p.poll() is None and kill_group(p, signal.SIGKILL)).start()


def task_files(t):
    out, root = [], t["dir"]
    for d, dirs, names in os.walk(root):
        dirs[:] = [x for x in dirs if not x.startswith(".") and x not in ("node_modules", "__pycache__")]
        for n in names:
            p = os.path.join(d, n)
            if n.startswith(".") or os.path.islink(p):
                continue
            try:
                st = os.stat(p)
            except OSError:
                continue
            if t.get("own") and st.st_mtime < t["start"]:
                continue  # в папке проекта показываем только то, что появилось или изменилось
            rel = os.path.relpath(p, root)
            out.append({"name": rel, "size": st.st_size, "url": "/f/%s/%s/%s" % (t["id"], t["tok"], urllib.parse.quote(rel))})
            if len(out) >= 60:
                return out
    return sorted(out, key=lambda f: f["name"])


def public(t):
    return {k: t.get(k) for k in ("id", "agent", "title", "mode", "model", "group", "status", "start", "end", "n", "last", "usd", "ask", "dir", "own", "effort", "used", "pin", "arch")}


# ---------- счётчик ----------
# доллары за миллион токенов: вход, запись в кэш 5 минут, запись на час, чтение кэша, выход
PRICES = {
    "claude-fable-5-2": (8, 10, 16, .2, 40), "claude-fable-5-1": (10, 12.5, 20, .25, 50), "claude-fable-5": (10, 12.5, 20, 1, 50),
    "claude-opus-5-5": (4, 5, 8, .2, 20), "claude-opus-5": (5, 6.25, 10, .5, 25), "claude-opus-4": (5, 6.25, 10, .5, 25),
    "claude-sonnet-5-5": (2, 2.5, 4, .1, 10), "claude-sonnet-5": (2, 2.5, 4, .2, 10), "claude-sonnet-4": (3, 3.75, 6, .3, 15),
    "claude-haiku-5-5": (.1, .125, .2, .01, .5), "claude-haiku-4-5": (1, 1.25, 2, .1, 5),
    "gpt-6.2-astra": (8, 10, 20, .4, 40), "gpt-6.2-sol": (2, 2.5, 5, .1, 10), "gpt-6.1-sol": (2, 2.5, 5, .1, 10),
    "gpt-6.1-terra": (1, 1.25, 2.5, .05, 5), "gpt-6-astra": (10, 12.5, 25, 1, 50), "gpt-6-sol": (2, 2.5, 5, .2, 10),
    "gpt-6-luna": (.1, .125, .25, .01, .5), "gpt-5.5": (5, 5, 5, .5, 30),
}


def price(model):
    best = ""
    for k in PRICES:
        if model.startswith(k) and len(k) > len(best):
            best = k
    return PRICES.get(best)


def cost(model, i, c5, c1, cr, o):
    p = price(model)
    if not p:
        return 0.0
    m = 5 if model.startswith("claude-haiku-5-5") and i + c5 + c1 + cr > 100000 else 1
    return m * (i * p[0] + c5 * p[1] + c1 * p[2] + cr * p[3] + o * p[4]) / 1e6


def db():
    c = sqlite3.connect(str(BASE / "schet.db"), timeout=30)
    c.execute("pragma journal_mode=wal")
    return c


def db_init():
    with db() as c:
        c.execute("create table if not exists use(id text primary key, ts int, src text, model text, proj text,"
                  " inp int, cw int, cr int, out int, usd real)")
        c.execute("create index if not exists use_ts on use(ts)")
        c.execute("create table if not exists files(path text primary key, off int, st text)")
        c.execute("create table if not exists mac(ts int primary key, cpu real, mem real, rx real, tx real)")
        c.execute("create table if not exists lim(src text primary key, ts int, data text)")


def set_limits(src, wins, ts):
    """wins: (минут в окне, занято %, когда сброс)"""
    if not wins:
        return
    with db() as c:
        c.execute("insert into lim values(?,?,?) on conflict(src) do update set ts=excluded.ts,data=excluded.data where excluded.ts>=lim.ts",
                  (src, int(ts), json.dumps([{"min": m, "pct": round(p or 0, 1), "reset": r} for m, p, r in wins])))


def iso(s):
    try:
        return calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return 0


def rows_claude(o, st, key):
    m = o.get("message") or {}
    u = m.get("usage")
    if o.get("type") != "assistant" or not u or not m.get("id") or not str(m.get("model", "")).startswith("claude"):
        return None
    cc = u.get("cache_creation") or {}
    c1 = cc.get("ephemeral_1h_input_tokens") or 0
    c5 = max(0, (u.get("cache_creation_input_tokens") or 0) - c1)
    return ("c:" + m["id"], iso(o.get("timestamp")), "claude", m["model"], o.get("cwd") or "",
            u.get("input_tokens") or 0, c5, c1, u.get("cache_read_input_tokens") or 0, u.get("output_tokens") or 0)


def rows_gpt(o, st, key):
    p = o.get("payload") or {}
    if o.get("type") == "turn_context":
        st["m"], st["p"] = p.get("model") or st.get("m", ""), p.get("cwd") or st.get("p", "")
    if p.get("type") != "token_count":
        return None
    ts, r = iso(o.get("timestamp")), p.get("rate_limits") or {}
    wins = [(w.get("window_minutes"), w.get("used_percent"), w.get("resets_at")) for w in (r.get("primary"), r.get("secondary")) if w]
    if wins and ts >= st.get("lt", 0):
        st["lt"], st["lw"] = ts, wins
    i = p.get("info") or {}
    u, tot = i.get("last_token_usage") or {}, (i.get("total_token_usage") or {}).get("total_tokens")
    if not u or tot == st.get("tot"):
        return None
    st["tot"] = tot
    cr, cw = u.get("cached_input_tokens") or 0, u.get("cache_write_input_tokens") or 0
    return ("g:" + key, ts, "gpt", st.get("m") or "gpt", st.get("p", ""), max(0, (u.get("input_tokens") or 0) - cr - cw), cw, 0, cr,
            u.get("output_tokens") or 0)


def rows_kimi(o, st, key):
    u = o.get("usage")
    if o.get("type") != "usage.record" or not u:
        return None
    return ("k:" + key, int((o.get("time") or 0) / 1000), "kimi", str(o.get("model") or "kimi").split("/")[-1], "",
            u.get("inputOther") or 0, u.get("inputCacheCreation") or 0, 0, u.get("inputCacheRead") or 0, u.get("output") or 0)


SOURCES = [(USER / ".claude/projects", "*.jsonl", rows_claude, (b'"usage"',)),
           (USER / ".codex/sessions", "rollout-*.jsonl", rows_gpt, (b'"token_count"', b'"turn_context"')),
           (USER / ".kimi-code/sessions", "wire.jsonl", rows_kimi, (b'"usage.record"',))]
scan = {"first": True, "done": 0, "all": 0}


def scan_usage():
    since, todo = time.time() - 62 * 86400, []
    with db() as c:
        known = {p: (o, s) for p, o, s in c.execute("select path,off,st from files")}
    for root, pat, fn, marks in SOURCES:
        for p in (root.rglob(pat) if root.is_dir() else []):
            try:
                s = p.stat()
            except OSError:
                continue
            if s.st_mtime > since and known.get(str(p), (0,))[0] != s.st_size:
                todo.append((s.st_mtime, p, fn, marks, s.st_size))
    todo.sort(key=lambda x: -x[0])
    scan.update(all=len(todo), done=0)
    for _, p, fn, marks, size in todo:
        off, st = known.get(str(p), (0, "{}"))
        st, rows = json.loads(st), []
        if off > size:
            off, st = 0, {}
        try:
            with open(str(p), "rb") as f:
                f.seek(off)
                for line in f:
                    if not line.endswith(b"\n"):
                        break
                    if any(m in line for m in marks):
                        try:
                            r = fn(json.loads(line), st, "%s:%d" % (p.parent.parent.parent.name + p.stem, off))
                        except (ValueError, AttributeError, TypeError):
                            r = None
                        if r and r[1]:
                            rows.append(r[:6] + (r[6] + r[7], r[8], r[9], cost(r[3], *r[5:])))
                    off += len(line)
        except OSError:
            continue
        if st.get("lw"):
            set_limits("gpt", st.pop("lw"), st["lt"])
        with db() as c:
            c.executemany("insert into use values(?,?,?,?,?,?,?,?,?,?) on conflict(id) do update set inp=excluded.inp,cw=excluded.cw,"
                          "cr=excluded.cr,out=excluded.out,usd=excluded.usd where excluded.out>use.out", rows)
            c.execute("insert or replace into files values(?,?,?)", (str(p), off, json.dumps(st)))
        scan["done"] += 1
    scan["first"] = False


_rate = {"v": 0, "t": 0, "src": ""}


def rub():
    if CFG.get("rate"):
        return float(CFG["rate"]), "ваш курс"
    if time.time() - _rate["t"] > (43200 if _rate["v"] else 600):
        _rate["t"] = time.time()
        try:
            x = urllib.request.urlopen("https://www.cbr.ru/scripts/XML_daily.asp", timeout=8).read().decode("cp1251")
            v = re.search(r"<CharCode>USD</CharCode>.*?<Value>([\d,]+)</Value>", x, re.S).group(1)
            d = re.search(r'Date="([\d.]+)"', x).group(1)
            _rate.update(v=float(v.replace(",", ".")), src="курс ЦБ на " + d)
            save_json(BASE / "kurs.json", _rate)
        except Exception:
            if not _rate["v"]:
                _rate.update({k: v for k, v in load_json(BASE / "kurs.json", {}).items() if k in ("v", "src")})
    return (_rate["v"], _rate["src"]) if _rate["v"] else (83.25, "курс ЦБ на 08.12.2026")


def usage(days):
    now = time.localtime()
    t0 = int(time.mktime((now.tm_year, now.tm_mon, now.tm_mday - days + 1, 0, 0, 0, 0, 0, -1)))
    rate, src = rub()
    tk = "sum(inp+cw+cr+out)"
    with db() as c:
        q = lambda s, *a: c.execute(s, a).fetchall()
        day = {}
        for d, s, u, n in q("select date(ts,'unixepoch','localtime'),src,sum(usd)," + tk + " from use where ts>=? group by 1,2", t0):
            day.setdefault(d, {})[s] = [round(u * rate), n]
        res = {
            "days": [], "rate": rate, "rate_src": src, "subs": CFG["subs"], "scan": dict(scan),
            "models": [{"m": m, "src": s, "rub": round(u * rate), "tok": n, "out": o, "priced": bool(price(m))} for m, s, u, n, o in
                       q("select model,src,sum(usd)," + tk + ",sum(out) from use where ts>=? group by 1,2 order by 3 desc,4 desc limit 12", t0)],
            "projects": [{"p": os.path.basename(p.rstrip("/")) or "Без папки", "rub": round(u * rate), "tok": n} for p, u, n in
                         q("select proj,sum(usd)," + tk + " from use where ts>=? group by 1 order by 2 desc limit 8", t0)],
            "hours": [[int(w), int(h), round(u * rate)] for w, h, u in
                      q("select strftime('%w',ts,'unixepoch','localtime'),strftime('%H',ts,'unixepoch','localtime'),sum(usd) from use where ts>=? group by 1,2", t0)],
            "prev": round((q("select sum(usd) from use where ts>=? and ts<?", t0 - days * 86400, t0)[0][0] or 0) * rate),
            "limits": {s: {"ts": t, "w": json.loads(d)} for s, t, d in q("select src,ts,data from lim")},
        }
    for i in range(days):
        d = time.strftime("%Y-%m-%d", time.localtime(t0 + i * 86400 + 43200))
        res["days"].append(dict(d=d, **day.get(d, {})))
    return res


# ---------- этот Мак ----------
libc = ctypes.CDLL("/usr/lib/libSystem.dylib")
libc.mach_host_self.restype = ctypes.c_uint
task_self = ctypes.c_uint.in_dll(libc, "mach_task_self_")
HOST = libc.mach_host_self()


def cores():
    n, info, cnt = ctypes.c_uint(), ctypes.POINTER(ctypes.c_uint)(), ctypes.c_uint()
    if libc.host_processor_info(HOST, 2, ctypes.byref(n), ctypes.byref(info), ctypes.byref(cnt)):
        return []
    r = [tuple(info[i * 4 + j] for j in range(4)) for i in range(n.value)]
    libc.vm_deallocate(task_self, ctypes.c_size_t(ctypes.addressof(info.contents)), ctypes.c_size_t(cnt.value * 4))
    return r


def sh(*a):
    try:
        return subprocess.run(a, capture_output=True, text=True, errors="replace", timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


MAC = {}
awake = None


def mac_static():
    s = sh("/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string", "hw.memsize", "hw.model", "kern.boottime").split("\n")
    name = sh("/usr/sbin/scutil", "--get", "ComputerName").strip() or socket.gethostname()
    name = re.sub(r"[-_ ]*[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$", "", name) or "Mac"  # у Маков из дата-центра имя с длинным номером
    MAC.update(name=name, chip=s[0], ram=int(s[1]),
               model=s[2], boot=int(re.search(r"sec = (\d+)", s[3]).group(1)), os=sh("/usr/bin/sw_vers", "-productVersion").strip())


def net():
    rx = tx = 0
    for l in sh("/usr/sbin/netstat", "-ibn").split("\n"):
        f = l.split()
        if len(f) >= 10 and f[0].startswith("en") and f[2].startswith("<Link"):
            rx, tx = rx + int(f[-5]), tx + int(f[-2])
    return rx, tx


def memory():
    s = sh("/usr/bin/vm_stat")
    pg = int(re.search(r"page size of (\d+)", s).group(1))
    v = {k.strip().strip('"'): int(n) for k, n in re.findall(r"^(.*?):\s+(\d+)\.", s, re.M)}
    return pg * (v.get("Anonymous pages", 0) - v.get("Pages purgeable", 0) + v.get("Pages wired down", 0) + v.get("Pages occupied by compressor", 0))


def procs():
    r, agents = [], {"claude": 0, "gpt": 0, "kimi": 0}
    for l in sh("/bin/ps", "-Acwwo", "pid=,uid=,pcpu=,rss=,comm=").split("\n"):
        f = l.split(None, 4)
        if len(f) < 5:
            continue
        n = f[4]
        a = {"claude": "claude", "codex": "gpt", "kimi": "kimi"}.get(n)
        if a:
            agents[a] += 1
        r.append({"pid": int(f[0]), "mine": int(f[1]) == os.getuid(), "cpu": float(f[2].replace(",", ".")), "mem": int(f[3]) * 1024, "name": n})
    top = sorted(r, key=lambda p: -p["cpu"])[:6]
    return top + [p for p in sorted(r, key=lambda p: -p["mem"])[:8] if p not in top], agents, len(r)


def sampler():
    prev, pn, pt, acc, minute = cores(), net(), time.time(), [], int(time.time() / 60)
    while True:
        time.sleep(3 if MAC.get("ts") else .5)
        try:
            cur, n, now = cores(), net(), time.time()
            per = []
            for a, b in zip(prev, cur):
                d = [(y - x) & 0xffffffff for x, y in zip(a, b)]
                per.append(round(100 * (1 - d[2] / (sum(d) or 1))))
            dt = max(.5, now - pt)
            cpu, used = round(sum(per) / (len(per) or 1), 1), memory()
            rx, tx = max(0, n[0] - pn[0]) / dt, max(0, n[1] - pn[1]) / dt
            top, ag, cnt = procs()
            du = shutil.disk_usage("/System/Volumes/Data" if os.path.isdir("/System/Volumes/Data") else "/")
            th = re.search(r"CPU_Speed_Limit\s*=\s*(\d+)", sh("/usr/bin/pmset", "-g", "therm"))
            sl = re.search(r"^\s*sleep\s+(\d+)(.*)$", sh("/usr/bin/pmset", "-g"), re.M)
            MAC.update(cpu=cpu, cores=per, mem=used, disk=du.total, free=du.free, rx=round(rx), tx=round(tx), top=top, agents=ag, procs=cnt,
                       speed=int(th.group(1)) if th else 100, nosleep=bool(sl and (sl.group(1) == "0" or "prevented" in sl.group(2))),
                       awake=bool(awake and awake.poll() is None), ts=int(now))
            acc.append((cpu, 100 * used / MAC["ram"], rx, tx))
            prev, pn, pt = cur, n, now
            if int(now / 60) != minute:
                minute = int(now / 60)
                with db() as c:
                    c.execute("insert or replace into mac values(?,?,?,?,?)", (minute * 60,) + tuple(round(sum(x) / len(acc), 1) for x in zip(*acc)))
                    c.execute("delete from mac where ts<?", (now - 8 * 86400,))
                acc = []
        except Exception as e:
            print("замер:", e, file=sys.stderr)


def mac_now(hours=24):
    t0 = int(time.time()) - hours * 3600
    step = max(60, hours * 3600 // 144)
    with db() as c:
        h = c.execute("select ts/?*?,avg(cpu),avg(mem),avg(rx),avg(tx) from mac where ts>=? group by 1 order by 1", (step, step, t0)).fetchall()
    return dict(MAC, hist=[[r[0]] + [round(x, 1) for x in r[1:]] for r in h], now=int(time.time()))


def set_awake(on):
    global awake
    if on and not (awake and awake.poll() is None):
        awake = subprocess.Popen(["/usr/bin/caffeinate", "-is", "-w", str(os.getpid())])
    elif not on and awake:
        awake.terminate()
        awake.wait()
        awake = None
    MAC["awake"] = bool(on)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        return None


opener = urllib.request.build_opener(NoRedirect)
FLEET = {}


def poll_one(m):
    try:
        r = opener.open(urllib.request.Request(m["url"] + "/api/mac", headers={"X-Mac-Key": m["key"]}), timeout=8)
        d = json.loads(r.read(2000000))
        if not isinstance(d, dict) or "cpu" not in d:
            raise ValueError("нет данных")
        FLEET[m["url"]] = {"ok": True, "seen": int(time.time()), "d": d}
        return ""
    except Exception as e:
        FLEET[m["url"]] = dict(FLEET.get(m["url"], {"d": None, "seen": 0}), ok=False)
        return str(e)


def fleet_loop():
    while True:
        for m in list(CFG["fleet"]):
            threading.Thread(target=poll_one, args=(m,), daemon=True).start()
        time.sleep(15)


def usage_loop():
    while True:
        try:
            scan_usage()
        except Exception as e:
            print("счётчик:", e, file=sys.stderr)
        time.sleep(30)


# ---------- сервер ----------
LOGIN = """<!DOCTYPE html><html lang=ru><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>Вход</title>
<style>body{font:18px/1.5 system-ui;margin:15vh auto;max-width:34em;padding:0 20px}code{background:#8882;padding:4px 8px;border-radius:6px}:root{color-scheme:light dark}</style>
<h1>Нужна ссылка с ключом</h1><p>Откройте Терминал на этом Маке и вставьте строку, она откроет панель:</p><p><code>open "$(python3 ~/.ai-paneli/app/yadro.py --ssylka)"</code></p>"""
TYPES = {".html": "text/html", ".htm": "text/html", ".css": "text/css", ".js": "text/javascript", ".json": "application/json", ".txt": "text/plain",
         ".md": "text/plain", ".csv": "text/plain", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".svg": "image/svg+xml",
         ".webp": "image/webp", ".gif": "image/gif", ".pdf": "application/pdf", ".mp3": "audio/mpeg", ".mp4": "video/mp4"}


class H(BaseHTTPRequestHandler):
    server_version, sys_version, timeout = "paneli", "", 60

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json", **h):
        if not isinstance(body, bytes):
            body = (body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)).encode("utf-8")
        self.send_response(code)
        if ctype.startswith("text/") or ctype.endswith("json") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        hd = {"Content-Type": ctype, "Content-Length": str(len(body)), "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
              "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY"}
        hd.update({k.replace("_", "-"): v for k, v in h.items()})
        for k, v in hd.items():
            if v:
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def host_ok(self):
        h = (self.headers.get("Host") or "").lower()
        return h in ("127.0.0.1:%d" % CFG["port"], "localhost:%d" % CFG["port"]) or h in CFG["hosts"]

    def authed(self):
        m = re.search(r"(?:^|;\s*)paneli=([\w\-]+)", self.headers.get("Cookie") or "")
        return bool(m) and hmac.compare_digest(m.group(1), CFG["key"])

    def do_GET(self):
        self.handle_req(self.get)

    def do_POST(self):
        self.handle_req(self.post)

    def handle_req(self, fn):
        try:
            if not self.host_ok():
                return self.send(421, {"error": "Этот адрес не разрешён"})
            u = urllib.parse.urlsplit(self.path)
            fn(u.path, {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()})
        except Bad as e:
            self.send(400, {"error": str(e)})
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            pass
        except Exception as e:
            print("запрос:", repr(e), file=sys.stderr)
            self.send(500, {"error": "Ошибка программы: %s" % e})

    def file(self, path):
        m = re.match(r"^/f/([\w\-]+)/([\w\-]+)/(.+)$", path)
        t = m and TASKS.get(m.group(1))
        if not t or not hmac.compare_digest(m.group(2), t["tok"]):
            return self.send(404, {"error": "Нет такого файла"})
        root = os.path.realpath(t["dir"])
        p = os.path.realpath(os.path.join(root, urllib.parse.unquote(m.group(3))))
        if not p.startswith(root + os.sep) or not os.path.isfile(p):
            return self.send(404, {"error": "Нет такого файла"})
        self.give(p, "sandbox allow-scripts allow-forms allow-modals")

    def give(self, p, csp, dl=False):
        if not os.path.isfile(p):
            return self.send(404, {"error": "Нет такого файла"})
        if os.path.getsize(p) > 300 * 1024 * 1024:
            return self.send(413, {"error": "Файл больше 300 МБ, заберите его другим способом"})
        ct = TYPES.get(os.path.splitext(p)[1].lower())
        with open(p, "rb") as f:
            self.send(200, f.read(), ct or "application/octet-stream", X_Frame_Options="",
                      Content_Security_Policy="" if ct == "application/pdf" else csp,
                      Content_Disposition="" if ct and not dl else "attachment; filename*=UTF-8''" + urllib.parse.quote(os.path.basename(p)))

    def stream(self, tid):
        """Вывод терминала потоком. После обрыва браузер сам продолжает с того же места."""
        t = TERM.get(tid)
        if not t:
            return self.send(204, b"", "text/plain")
        self.send_response(200)
        for k, v in (("Content-Type", "text/event-stream"), ("Cache-Control", "no-store"), ("Connection", "close"), ("X-Accel-Buffering", "no")):
            self.send_header(k, v)
        self.end_headers()
        pos = int(self.headers.get("Last-Event-ID") or 0)
        while True:
            with t.cv:
                if pos >= t.start + len(t.buf) and t.alive:
                    t.cv.wait(15)
                pos = max(pos, t.start)
                d = t.buf[pos - t.start:]
            if d:
                pos += len(d)
                self.wfile.write(b"id: %d\ndata: %s\n\n" % (pos, base64.b64encode(d)))
            elif not t.alive:
                self.wfile.write(b"event: end\ndata: 1\n\n")
                return
            else:
                self.wfile.write(b": \n\n")
            self.wfile.flush()

    def screen(self):
        key = self.headers.get("Sec-WebSocket-Key") or ""
        if (self.headers.get("Upgrade") or "").lower() != "websocket" or not key:
            return self.send(200, {"on": screen_on(), "user": USER.name})
        if urllib.parse.urlsplit(self.headers.get("Origin") or "").netloc.lower() != (self.headers.get("Host") or "").lower():
            return self.send(403, {"error": "Нужен вход"})
        try:
            vnc = socket.create_connection(("127.0.0.1", VNC), 5)
        except OSError:
            return self.send(502, {"error": "Общий экран на Маке выключен"})
        vnc.settimeout(None)
        self.close_connection = True
        ok = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        self.wfile.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n" % ok).encode())
        self.connection.settimeout(None)
        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        bridge(self.connection, vnc)

    def get(self, path, q):
        if path.startswith("/f/"):
            return self.file(path)
        if path == "/api/mac" and hmac.compare_digest((self.headers.get("X-Mac-Key") or "").encode(), CFG["mac_key"].encode()):
            return self.send(200, mac_now())
        if "k" in q and re.match(r"^/\w*$", path):
            if not hmac.compare_digest(q["k"].encode(), CFG["key"].encode()):
                return self.send(403, LOGIN, "text/html")
            return self.send(200, "<!DOCTYPE html><meta charset=utf-8><script>location.replace(location.pathname)</script>", "text/html",
                             Set_Cookie="paneli=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=31536000" % CFG["key"])
        m = re.match(r"^/znachok/(\w+)\.png$", path)
        if m and (HERE / "znachki" / (m.group(1) + ".png")).exists():
            return self.send(200, (HERE / "znachki" / (m.group(1) + ".png")).read_bytes(), "image/png")
        if not self.authed():
            return self.send(401, LOGIN if not path.startswith("/api") else {"error": "Нужен вход"}, "text/html" if not path.startswith("/api") else "application/json")
        on = [p for p in PANELS if p in CFG["panels"] and (HERE / (p + ".html")).exists()]
        name = path.strip("/") or (on[0] if on else "")
        if name in on:
            s = (HERE / (name + ".html")).read_text("utf-8")
            live = json.dumps({"me": name, "panels": [[p, PANELS[p]] for p in on]}, ensure_ascii=False)
            s = s.replace("</title>", "</title>\n<link rel=\"manifest\" href=\"/manifest?p=%s\" crossorigin=\"use-credentials\">"
                          "<meta name=\"apple-mobile-web-app-capable\" content=\"yes\"><link rel=\"apple-touch-icon\" href=\"/znachok/%s.png\">"
                          "<link rel=\"icon\" href=\"/znachok/%s.png\">" % (name, name, name), 1)
            return self.send(200, s.replace("<script>", "<script>window.LIVE=%s</script>\n<script>" % live, 1), "text/html")
        if path == "/manifest" and q.get("p") in PANELS:
            p = q["p"]
            return self.send(200, {"name": PANELS[p], "short_name": PANELS[p], "display": "standalone", "start_url": "/%s?k=%s" % (p, CFG["key"]),
                                   "icons": [{"src": "/znachok/%s.png" % p, "sizes": "512x512", "type": "image/png"}]}, "application/manifest+json")
        if path == "/api/sessions":
            return self.send(200, sessions(min(100, int(q.get("n", 30))), q.get("q", "")))
        m = re.match(r"^/api/sessions/([0-9a-f\-]{36})$", path)
        if m:
            return self.send(200, [{"k": k, "x": x} for k, x in history(m.group(1), 60)])
        if path == "/api/ekran":
            return self.screen()
        if path == "/api/bufer":
            r = subprocess.run(["/usr/bin/pbpaste", "-pboard", PB], stdout=subprocess.PIPE, timeout=5, env=dict(os.environ, LANG="en_US.UTF-8"))
            return self.send(200, {"text": r.stdout[:500000].decode("utf-8", "replace")})
        if path == "/api/text":
            return self.send(200, open_text(q.get("path")))
        if path == "/api/limits":
            with db() as c:
                return self.send(200, {s: {"ts": t, "w": json.loads(d)} for s, t, d in c.execute("select src,ts,data from lim")})
        if path == "/api/commands":
            return self.send(200, load_json(BASE / "komandy.json", []))
        if path == "/api/plan":
            return self.send(200, CFG["plan"])
        if path == "/api/game":
            if q.get("tz") and q["tz"][:60] != CFG.get("tz"):
                with lock:
                    CFG["tz"] = q["tz"][:60]
                    save_cfg()
            return self.send(200, score(0))
        if path == "/api/phone":
            return self.send(200, {"url": phone_link(q.get("p", "") if q.get("p") in PANELS else "")})
        if path == "/api/files":
            return self.send(200, listing(q.get("path")))
        if path.startswith("/d/"):
            return self.give(home_path(urllib.parse.unquote(path[3:])), "sandbox", "dl" in q)
        if path == "/api/term":
            return self.send(200, [{"id": t.id, "t": t.t} for t in list(TERM.values())])
        m = re.match(r"^/api/term/(\w+)$", path)
        if m:
            return self.stream(m.group(1))
        if path == "/api/agents":
            return self.send(200, agents_info())
        if path == "/api/tasks":
            with lock:
                ts = sorted(TASKS.values(), key=lambda t: t["id"], reverse=True)[:80]
            return self.send(200, [public(t) for t in ts])
        m = re.match(r"^/api/tasks/([\w\-]+)$", path)
        if m:
            t = self.task(m.group(1))
            return self.send(200, dict(public(t), part=t.get("part") or "", events=events(t["id"], int(q.get("from", 0))), files=None if q.get("f") == "0" else task_files(t), folder=t["dir"]))
        if path == "/api/usage":
            return self.send(200, usage(min(60, max(1, int(q.get("days", 30))))))
        if path == "/api/mac":
            return self.send(200, mac_now(min(168, max(1, int(q.get("hours", 24))))))
        if path == "/api/fleet":
            return self.send(200, {"macs": [dict({"name": m["name"], "url": m["url"]}, **FLEET.get(m["url"], {"ok": None, "d": None, "seen": 0}))
                                            for m in CFG["fleet"]], "my_key": CFG["mac_key"]})
        self.send(404, {"error": "Нет такой страницы"})

    def task(self, tid):
        t = TASKS.get(tid)
        if not t:
            raise Bad("Задача не найдена")
        return t

    def post(self, path, q):
        o = urllib.parse.urlsplit(self.headers.get("Origin") or "")
        if not self.authed() or o.netloc.lower() != (self.headers.get("Host") or "").lower():
            return self.send(403, {"error": "Нужен вход"})
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            self.close_connection = True
            return self.send(413, {"error": "Файлы больше 25 МБ не помещаются"})
        try:
            b = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            raise Bad("Непонятный запрос")
        if path == "/api/tasks":
            text = str(b.get("text") or "").strip()
            ag = [a for a in b.get("agents") or [] if a in AGENTS]
            if not text:
                raise Bad("Напишите задачу")
            if not ag:
                raise Bad("Выберите, кто будет делать")
            miss = [AGENTS[a][0] for a in ag if not find_bin(a)]
            if miss:
                raise Bad("На этом Маке не установлен: " + ", ".join(miss))
            model = str(b.get("model") or "")
            if model and not re.match(r"^[A-Za-z0-9][\w.\-/]{0,60}$", model):
                raise Bad("Непонятное название модели")
            effort = b.get("effort") if b.get("effort") in EFFORTS else ""
            sid, folder = str(b.get("sid") or ""), folder_ok(b.get("folder"))
            if sid:
                p = session_file(sid)
                ag, folder = ["claude"], folder_ok(session_info(p, p.stat())["folder"])
            g = secrets.token_hex(4) if len(ag) > 1 or b.get("group") else ""
            return self.send(200, [public(new_task(a, text, b.get("mode") if b.get("mode") in MODES else "files", model if len(ag) == 1 else "", g,
                                                   b.get("files") or [], str(b.get("title") or ""), folder, sid, effort if a != "kimi" else "")) for a in ag])
        m = re.match(r"^/api/tasks/([\w\-]+)/(stop|reply|delete|finder|answer|edit)$", path)
        if m:
            t, act = self.task(m.group(1)), m.group(2)
            live = t["status"] in ("run", "wait")
            if act == "stop" and live:
                stop_task(t["id"])
            elif act == "answer":
                answer(t, b)
            elif act == "edit":
                if str(b.get("title") or "").strip():
                    t["title"] = str(b["title"]).strip()[:90]
                for k in ("pin", "arch"):
                    if k in b:
                        t[k] = bool(b[k])
                save_task(t)
            elif act == "reply":
                text = str(b.get("text") or "").strip()
                if text and t["status"] == "run" and t["agent"] == "claude":
                    if t.get("ask"):
                        answer(t, {"id": t["ask"]["id"], "text": text})
                    else:
                        say(t, with_files(text, save_files(Path(t["dir"]), b.get("files") or [])))
                        add_event(t, "me", text)
                    return self.send(200, public(t))
                with lock:
                    if t["status"] in ("run", "wait"):
                        raise Bad("Помощник ещё работает, дождитесь ответа")
                    if not text:
                        raise Bad("Напишите сообщение")
                    if not find_bin(t["agent"]):
                        raise Bad("Помощник не установлен")
                    t["status"] = "wait"
                if b.get("mode") in MODES:
                    t["mode"] = b["mode"]
                if re.match(r"^([A-Za-z0-9][\w.\-/]{0,60})?$", str(b.get("model", "-"))):
                    t["model"] = b["model"]
                if b.get("effort") in ("",) + EFFORTS and t["agent"] != "kimi":
                    t["effort"] = b["effort"]
                add_event(t, "me", text)
                go(t, with_files(text, save_files(Path(t["dir"]), b.get("files") or [])))
            elif act == "delete":
                if live:
                    raise Bad("Сначала остановите задачу")
                with lock:
                    TASKS.pop(t["id"], None)
                    shutil.rmtree(str(tdir(t["id"])), ignore_errors=True)
            elif act == "finder":
                subprocess.run(["/usr/bin/open", t["dir"]], timeout=10)
            return self.send(200, public(t))
        if path == "/api/plan":
            plan_set(b)
            return self.send(200, CFG["plan"])
        if path == "/api/phone":
            phone(bool(b.get("on")))
            return self.send(200, {"url": phone_link(b.get("p", "") if b.get("p") in PANELS else "")})
        if path == "/api/bufer":
            subprocess.run(["/usr/bin/pbcopy", "-pboard", PB], input=str(b.get("text") or "")[:500000].encode("utf-8"), timeout=5, env=dict(os.environ, LANG="en_US.UTF-8"))
            return self.send(200, {"ok": True})
        if path in ("/api/text", "/api/rename"):
            try:
                if path == "/api/text":
                    return self.send(200, save_text(b))
                a = home_path(b.get("path"))
                n = re.sub(r"[/\x00]", "_", str(b.get("name") or "").strip()).lstrip(".")
                z = home_path(os.path.join(os.path.dirname(os.path.relpath(a, os.path.realpath(str(USER)))), n))
                if not n or os.path.dirname(a) == os.path.realpath(str(USER)) and os.path.basename(a) in KEEP or a == os.path.realpath(str(USER)):
                    raise Bad("Так назвать нельзя")
                if os.path.lexists(z):
                    raise Bad("Такое имя уже есть")
                os.rename(a, z)
            except OSError as e:
                raise Bad("macOS не разрешил: " + (e.strerror or str(e)))
            return self.send(200, {"ok": True})
        if path in ("/api/upload", "/api/mkdir", "/api/trash"):
            d = home_path(b.get("path"))
            try:
                if path == "/api/upload":
                    save_files(Path(d), b.get("files") or [])
                elif path == "/api/mkdir":
                    os.mkdir(home_path(os.path.join(str(b.get("path") or ""), re.sub(r"[/\x00]", "_", str(b.get("name") or "Новая папка")))))
                else:
                    if d == os.path.realpath(str(USER)) or os.path.dirname(d) == os.path.realpath(str(USER)) and os.path.basename(d) in KEEP:
                        raise Bad("Эту папку убирать нельзя")
                    n = os.path.basename(d)
                    while os.path.lexists(str(USER / ".Trash" / n)):
                        n = "%s %s%s" % (os.path.splitext(os.path.basename(d))[0], secrets.token_hex(2), os.path.splitext(d)[1])
                    os.rename(d, str(USER / ".Trash" / n))
            except OSError as e:
                raise Bad("macOS не разрешил: " + (e.strerror or str(e)))
            return self.send(200, {"ok": True})
        if path == "/api/term":
            if len(TERM) >= 4:
                raise Bad("Открыто уже 4 терминала, закройте лишний")
            sid = str(b.get("sid") or "")
            if sid:
                session_file(sid)
            first = "claude --resume " + sid if sid else b.get("run") if b.get("run") in ("claude", "codex", "kimi") else ""
            return self.send(200, {"id": Term(folder_ok(b.get("folder")) or str(USER), b.get("cols") or 80, b.get("rows") or 24, first).id})
        m = re.match(r"^/api/term/(\w+)/(in|size|close)$", path)
        if m:
            t = TERM.get(m.group(1))
            if not t:
                raise Bad("Этот терминал уже закрыт")
            if m.group(2) == "in":
                d = str(b.get("d") or "").encode("utf-8")
                while d:
                    d = d[os.write(t.fd, d[:512]):]
            elif m.group(2) == "size":
                t.size(b.get("cols") or 80, b.get("rows") or 24)
            else:
                t.close()
            return self.send(200, {"ok": True})
        if path == "/api/subs":
            with lock:
                CFG["subs"] = {a: max(0, min(10 ** 7, int(b.get(a) or 0))) for a in AGENTS}
                save_cfg()
            return self.send(200, CFG["subs"])
        if path == "/api/awake":
            with lock:
                CFG["awake"] = bool(b.get("on"))
                set_awake(CFG["awake"])
                save_cfg()
            return self.send(200, {"awake": CFG["awake"]})
        if path == "/api/kill":
            pid, name = int(b.get("pid") or 0), str(b.get("name") or "")
            if pid < 2 or pid == os.getpid() or not any(p["pid"] == pid and p["name"] == name and p["mine"] for p in procs()[0]):
                raise Bad("Эта программа уже закрыта или её нельзя закрыть отсюда")
            os.kill(pid, signal.SIGTERM)
            return self.send(200, {"ok": True})
        if path == "/api/fleet":
            url = str(b.get("url") or "").strip().rstrip("/")
            if b.get("remove"):
                with lock:
                    CFG["fleet"] = [m for m in CFG["fleet"] if m["url"] != url]
                    save_cfg()
                return self.send(200, {"ok": True})
            if not re.match(r"^https?://[\w.\-]+(:\d+)?$", url):
                raise Bad("Адрес должен быть вида https://mac-2.имя.ts.net")
            m = {"name": str(b.get("name") or "").strip()[:40] or url.split("//")[1].split(".")[0], "url": url, "key": str(b.get("key") or "").strip()}
            if not re.match(r"^[\w\-]{10,100}$", m["key"]):
                raise Bad("Вставьте ключ того Мака")
            if poll_one(m):
                raise Bad("Мак не ответил. Проверьте адрес, ключ и что он включён")
            with lock:
                CFG["fleet"] = [x for x in CFG["fleet"] if x["url"] != url] + [m]
                save_cfg()
            return self.send(200, {"ok": True})
        self.send(404, {"error": "Нет такой команды"})


def main():
    global CFG
    if "--pty" in sys.argv:  # дочерний процесс терминала: взять себе этот экран и стать zsh
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        os.execv("/bin/zsh", ["-zsh"])
    CFG = setup()
    if "--ssylka" in sys.argv:
        return print("http://127.0.0.1:%d/?k=%s" % (CFG["port"], CFG["key"]))
    srv = ThreadingHTTPServer(("127.0.0.1", CFG["port"]), H)
    srv.daemon_threads = True
    db_init()
    load_tasks()
    mac_static()
    set_awake(CFG["awake"])
    for f in (sampler, usage_loop, fleet_loop, plan_loop):
        threading.Thread(target=f, daemon=True).start()

    def bye(*a):
        for p in list(PROC.values()) + [t.p for t in list(TERM.values())]:
            kill_group(p, signal.SIGTERM)
        os._exit(0)
    signal.signal(signal.SIGTERM, bye)
    signal.signal(signal.SIGINT, bye)
    print("Панели работают: http://127.0.0.1:%d" % CFG["port"], flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
