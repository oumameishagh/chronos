#!/usr/bin/env python3
"""Making-of automatisé — Nuit de l'Info 2026.

Usage :
  python makingof.py post --kind commit --out out   # après un push
  python makingof.py post --kind fail   --out out   # après un échec de CI
  python makingof.py backfill --out out             # rattrapage : posts pour les anciens commits
  python makingof.py reel --out out [--hours 2]     # reel des N dernières heures
  python makingof.py reel --out out --timelapse     # timelapse final de toute la nuit

IA (variable LLM_PROVIDER) :
  groq      (défaut, GRATUIT sans carte bancaire, secret GROQ_API_KEY)
  deepseek  (payant, très bon marché, secret DEEPSEEK_API_KEY)
  anthropic (payant, secret ANTHROPIC_API_KEY)
  Sans clé ou en cas d'erreur : mode dégradé (message de commit brut).
"""
import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent          # dossier makingof/
ACCROCHE = (ROOT / "prompts" / "accroche.md").read_text(encoding="utf-8")
THEME = json.loads((ROOT / "theme.json").read_text(encoding="utf-8"))
TZ = ZoneInfo(os.getenv("TZ_NAME", "Europe/Paris"))
DEJAVU = Path("/usr/share/fonts/truetype/dejavu")
W, H = 1080, 1920                                       # format vertical (reel)
CARD_W, CARD_H = 1080, 1350                             # format post (4:5)

# Fichiers jamais envoyés à l'IA (sécurité : pas de secrets dans les posts)
DIFF_EXCLUDE = [":(exclude)*.env", ":(exclude)*.env.*", ":(exclude)*.lock",
                ":(exclude)*.pem", ":(exclude)*.key", ":(exclude)package-lock.json"]
SECRET_RE = re.compile(r"(?i)(api[_-]?key|secret|token|password|passwd)\s*[:=]\s*\S+")

PROVIDERS = {
    "groq":      ("https://api.groq.com/openai/v1/chat/completions", "GROQ_API_KEY", "openai/gpt-oss-120b"),
    "deepseek":  ("https://api.deepseek.com/chat/completions", "DEEPSEEK_API_KEY", "deepseek-flash"),
    "anthropic": ("https://api.anthropic.com/v1/messages", "ANTHROPIC_API_KEY", "claude-sonnet-5-5"),
}


# ---------------------------------------------------------------- utilitaires
def sh(*cmd: str) -> str:
    return subprocess.run(cmd, capture_output=True, text=True).stdout.strip()


def now() -> dt.datetime:
    return dt.datetime.now(TZ)


def font(size: int, bold: bool = False):
    custom = THEME.get("police_gras" if bold else "police")
    candidates = [ROOT / "fonts" / custom] if custom else []
    candidates.append(DEJAVU / ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"))
    for c in candidates:
        try:
            return ImageFont.truetype(str(c), size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def load_feed(out: Path) -> list:
    f = out / "feed.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def save_feed(out: Path, feed: list) -> None:
    feed.sort(key=lambda e: e["time"], reverse=True)
    (out / "feed.json").write_text(json.dumps(feed, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- IA
def llm(prompt: str, max_tokens: int = 600):
    """Appelle l'IA choisie. Retourne None si pas de clé ou erreur (mode dégradé)."""
    provider = (os.getenv("LLM_PROVIDER") or "groq").lower()
    if provider not in PROVIDERS:
        print(f"[makingof] LLM_PROVIDER inconnu « {provider} », j'utilise groq", file=sys.stderr)
        provider = "groq"
    url, key_env, default_model = PROVIDERS[provider]
    key = os.getenv(key_env)
    if not key:
        print(f"[makingof] pas de clé {key_env} : mode dégradé", file=sys.stderr)
        return None
    model = os.getenv("MODEL") or default_model
    for attempt in range(3):                          # 3 essais si la limite gratuite est atteinte
        try:
            if provider == "anthropic":
                r = requests.post(url, timeout=90, headers={
                    "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                    json={"model": model, "max_tokens": max_tokens, "system": ACCROCHE,
                          "messages": [{"role": "user", "content": prompt}]})
            else:
                body = {"model": model, "max_tokens": max_tokens,
                        "messages": [{"role": "system", "content": ACCROCHE},
                                     {"role": "user", "content": prompt}]}
                if provider == "groq":                # modèle « qui réfléchit » : on limite la réflexion
                    body.update({"max_tokens": max_tokens + 1500, "reasoning_effort": "low"})
                r = requests.post(url, timeout=90, json=body,
                                  headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
            if r.status_code == 429:                  # limite gratuite : on attend puis on réessaie
                wait = min(float(r.headers.get("retry-after") or 20), 60)
                print(f"[makingof] limite atteinte, nouvel essai dans {wait:.0f} s", file=sys.stderr)
                time.sleep(wait)
                continue
            if not r.ok or not r.text.strip().startswith("{"):
                print(f"[makingof] IA ({provider}) HTTP {r.status_code} : {r.text[:300]!r}", file=sys.stderr)
                return None
            data = r.json()
            if provider == "anthropic":
                return "".join(b.get("text", "") for b in data["content"]).strip()
            return (data["choices"][0]["message"].get("content") or "").strip() or None
        except Exception as e:  # noqa: BLE001
            print(f"[makingof] IA indisponible ({provider}) : {e}", file=sys.stderr)
            return None
    return None


def llm_json(prompt: str):
    txt = llm(prompt + "\n\nRéponds UNIQUEMENT avec un objet JSON valide, sans texte autour.")
    if not txt:
        return None
    m = re.search(r"\{.*\}", txt, re.S)
    try:
        return json.loads(m.group(0)) if m else None
    except json.JSONDecodeError:
        return None


# ---------------------------------------------------------------- contexte git
def git_context(ref: str = "HEAD") -> dict:
    stat = sh("git", "show", ref, "--stat", "--format=", "--", ".", *DIFF_EXCLUDE)
    diff = sh("git", "show", ref, "--unified=0", "--format=", "--", ".", *DIFF_EXCLUDE)
    diff = SECRET_RE.sub(r"\1=***", diff)[:3000]   # limite gratuite : diff court
    return {
        "sha": sh("git", "rev-parse", ref),
        "msg": sh("git", "log", "-1", "--pretty=%s%n%b", ref),
        "author": sh("git", "log", "-1", "--pretty=%an", ref),
        "date": sh("git", "log", "-1", "--pretty=%aI", ref),
        "n": sh("git", "rev-list", "--count", ref) or "?",
        "stat": stat,
        "diff": diff,
    }


# ---------------------------------------------------------------- visuels
def wrap(draw, text, fnt, width_px):
    lines = []
    for para in text.split("\n"):
        words, line = para.split(), ""
        for w in words:
            test = (line + " " + w).strip()
            if draw.textlength(test, font=fnt) <= width_px:
                line = test
            else:
                if line:
                    lines.append(line)
                line = w
        lines.append(line)
    return lines


def accent(kind: str) -> str:
    return {"fail": THEME["couleur_echec"], "reel": THEME["couleur_reel"]}.get(kind, THEME["couleur_commit"])


def make_card(path: Path, titre: str, post: str, iteration: str, kind: str, when: str) -> None:
    acc = accent(kind)
    img = Image.new("RGB", (CARD_W, CARD_H), THEME["fond"])
    d = ImageDraw.Draw(img)
    m = 80
    d.rectangle([0, 0, CARD_W, 14], fill=acc)
    logo = THEME.get("logo")
    if logo and (ROOT / logo).exists():
        lg = Image.open(ROOT / logo).convert("RGBA")
        lg.thumbnail((140, 140))
        img.paste(lg, (CARD_W - m - lg.width, 50), lg)
    label = {"commit": "NOUVEAU COMMIT", "fail": "ÉCHEC DE LA CI", "reel": "RÉSUMÉ"}.get(kind, "")
    d.text((m, 70), f"{label}  ·  {when}", font=font(34, True), fill=acc)
    y = 150
    f_t = font(64, True)
    for line in wrap(d, titre, f_t, CARD_W - 2 * m - 160)[:3]:
        d.text((m, y), line, font=f_t, fill=THEME["texte"])
        y += 80
    y += 30
    f_p = font(38)
    for line in wrap(d, post, f_p, CARD_W - 2 * m)[:12]:
        d.text((m, y), line, font=f_p, fill=THEME["texte"])
        y += 52
    if iteration:
        y += 30
        d.rounded_rectangle([m - 20, y - 10, CARD_W - m + 20, y + 150], 20, outline=acc, width=3)
        f_i = font(32)
        for i, line in enumerate(wrap(d, "Itération : " + iteration, f_i, CARD_W - 2 * m - 20)[:3]):
            d.text((m, y + 10 + i * 44), line, font=f_i, fill=acc)
    d.text((m, CARD_H - 90), f"{THEME['hashtag']} · {THEME['nom_equipe']} · Making-of",
           font=font(30), fill=THEME["texte_secondaire"])
    img.save(path)


def screenshot(url: str, path: Path) -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page(viewport={"width": 540, "height": 960}, device_scale_factor=2)
            pg.goto(url, wait_until="networkidle", timeout=45000)
            pg.screenshot(path=str(path))
            b.close()
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[makingof] capture impossible : {e}", file=sys.stderr)
        return False


def to_vertical(src: Path, dst: Path) -> None:
    im = Image.open(src).convert("RGB")
    im.thumbnail((W, H))
    canvas = Image.new("RGB", (W, H), THEME["fond"])
    canvas.paste(im, ((W - im.width) // 2, (H - im.height) // 2))
    canvas.save(dst)


# ---------------------------------------------------------------- publication
def discord(text: str, file: Path = None) -> None:
    hook = os.getenv("DISCORD_WEBHOOK")
    if not hook:
        return
    try:
        files = {"file": (file.name, open(file, "rb"))} if file and file.exists() else None
        requests.post(hook, data={"content": text[:1900]}, files=files, timeout=60).raise_for_status()
    except Exception as e:  # noqa: BLE001
        print(f"[makingof] Discord : {e}", file=sys.stderr)


def telegram(text: str, file: Path = None) -> None:
    """Publie sur un canal Telegram. Le bot doit être administrateur du canal."""
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (token and chat):
        return
    api = f"https://api.telegram.org/bot{token}"
    try:
        if file and file.exists() and file.stat().st_size < 49_000_000:   # limite bot : 50 Mo
            method, field = ("sendVideo", "video") if file.suffix == ".mp4" else ("sendPhoto", "photo")
            with open(file, "rb") as fh:
                r = requests.post(f"{api}/{method}", files={field: fh}, timeout=120,
                                  data={"chat_id": chat, "caption": text[:1024], "parse_mode": "HTML"})
        else:
            r = requests.post(f"{api}/sendMessage", timeout=60,
                              data={"chat_id": chat, "text": text[:4096], "parse_mode": "HTML"})
        if not r.ok:
            print(f"[makingof] Telegram {r.status_code} : {r.text[:200]}", file=sys.stderr)
    except Exception as e:  # noqa: BLE001
        print(f"[makingof] Telegram : {e}", file=sys.stderr)


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def publish(titre: str, post: str, iteration: str = "", file: Path = None, prefix: str = "",
            discord_too: bool = True) -> None:
    """Envoie un post sur Telegram (et Discord si configuré)."""
    it = f"\n\n<i>🔁 {esc(iteration)}</i>" if iteration else ""
    telegram(f"{prefix}<b>{esc(titre)}</b>\n\n{esc(post)}{it}", file)
    if discord_too:
        discord(f"{prefix}**{titre}**\n{post}" + (f"\n_Itération : {iteration}_" if iteration else ""),
                file if not file or file.stat().st_size < 24_000_000 else None)


# ---------------------------------------------------------------- posts
def commit_post(out: Path, ref: str, take_shot: bool, notify: bool, catchup: bool = False) -> dict:
    g = git_context(ref)
    t = dt.datetime.fromisoformat(g["date"]).astimezone(TZ) if g["date"] else now()
    when = t.strftime("%Hh%M")
    prompt = (f"Événement : commit n°{g['n']} de {g['author']} à {when}.\n"
              f"Message : {g['msg']}\nFichiers modifiés :\n{g['stat']}\n"
              f"Diff (extrait) :\n{g['diff']}\n"
              "Écris un post de making-of qui explique ce qui a changé et pourquoi.\n"
              'Format JSON : {"titre": "8 mots max", "post": "400 caractères max", '
              '"iteration": "1 phrase : avant → après et pourquoi"}')
    last = g["stat"].splitlines()[-1].strip() if g["stat"] else ""
    fallback = {"titre": f"Commit n°{g['n']}", "post": g["msg"] or "Nouveau commit.", "iteration": last}
    data = llm_json(prompt) or fallback
    titre, post, iteration = (str(data.get(k) or fallback[k]) for k in ("titre", "post", "iteration"))

    stamp = f"{t.strftime('%Y%m%d-%H%M%S')}-{g['sha'][:7]}"
    card = out / "media" / "cards" / f"{stamp}.png"
    make_card(card, titre, post, iteration, "commit", when)

    shot_rel = None
    if take_shot and os.getenv("SITE_URL"):
        time.sleep(int(os.getenv("DEPLOY_WAIT", "60")))      # laisser le déploiement finir
        shot = out / "media" / "shots" / f"{stamp}.png"
        if screenshot(os.environ["SITE_URL"], shot):
            shot_rel = str(shot.relative_to(out))

    entry = {"id": stamp, "sha": g["sha"], "time": t.isoformat(), "kind": "commit", "titre": titre,
             "post": post, "iteration": iteration, "card": str(card.relative_to(out)), "shot": shot_rel}
    if notify:
        publish(titre, post, iteration, card, prefix=f"⏪ {when} · " if catchup else "",
                discord_too=not catchup)
    return entry


def cmd_post(kind: str, out: Path) -> None:
    feed = load_feed(out)
    if kind == "commit":
        if any(e.get("sha") == sh("git", "rev-parse", "HEAD") for e in feed):
            print("[makingof] commit déjà publié.")
            return
        entry = commit_post(out, "HEAD", take_shot=True, notify=True)
    else:
        t = now()
        when = t.strftime("%Hh%M")
        name, msg = os.getenv("FAIL_NAME", "CI"), os.getenv("FAIL_MSG", "")
        prompt = (f"Événement : le workflow « {name} » vient d'ÉCHOUER à {when}.\n"
                  f"Dernier commit : {msg}\nÉcris un post de making-of qui raconte cet échec.\n"
                  'Format JSON : {"titre": "8 mots max", "post": "400 caractères max", '
                  '"iteration": "1 phrase : ce qu\'on va corriger"}')
        fallback = {"titre": f"Le build « {name} » est cassé", "post": f"À {when}, la CI a échoué sur : {msg}",
                    "iteration": "On cherche la cause et on corrige."}
        data = llm_json(prompt) or fallback
        titre, post, iteration = (str(data.get(k) or fallback[k]) for k in ("titre", "post", "iteration"))
        stamp = f"{t.strftime('%Y%m%d-%H%M%S')}-fail"
        card = out / "media" / "cards" / f"{stamp}.png"
        make_card(card, titre, post, iteration, "fail", when)
        entry = {"id": stamp, "time": t.isoformat(), "kind": "fail", "titre": titre, "post": post,
                 "iteration": iteration, "card": str(card.relative_to(out)), "shot": None}
        publish(titre, post, iteration, card, prefix="🟥 ")
    feed.append(entry)
    save_feed(out, feed)
    print(json.dumps(entry, ensure_ascii=False, indent=1))


def cmd_backfill(out: Path) -> None:
    """Rattrapage : un post par ancien commit de la branche (sans doublon)."""
    feed = load_feed(out)
    done = {e.get("sha") for e in feed}
    shas = sh("git", "rev-list", "--reverse", "--no-merges", "HEAD").split()
    todo = [s for s in shas if s not in done][-int(os.getenv("BACKFILL_MAX", "60")):]
    print(f"[makingof] rattrapage de {len(todo)} commit(s)…")
    for i, sha in enumerate(todo, 1):
        entry = commit_post(out, sha, take_shot=False, notify=True, catchup=True)
        feed.append(entry)
        save_feed(out, feed)                                  # sauvegarde au fur et à mesure
        print(f"  {i}/{len(todo)} {entry['titre']}")
        time.sleep(float(os.getenv("BACKFILL_PAUSE", "15")))   # respecter les limites de l'API
    discord(f"⏪ Rattrapage : {len(todo)} étapes de notre nuit sont maintenant racontées sur la page making-of !")


# ---------------------------------------------------------------- reels
def cmd_reel(out: Path, timelapse: bool, hours: float) -> None:
    t = now()
    stamp = t.strftime("%Y%m%d-%H%M%S")
    feed = load_feed(out)
    since = t - dt.timedelta(hours=hours)
    items = [e for e in reversed(feed) if e["kind"] != "reel"
             and (timelapse or dt.datetime.fromisoformat(e["time"]) >= since)]
    if not items:
        print("[makingof] rien de nouveau pour un reel.")
        return
    if not timelapse:
        items = items[-12:]                                   # reel ≤ 30 s : 12 étapes max

    tmp = Path(tempfile.mkdtemp())
    titres = [e["titre"] for e in items]
    first = dt.datetime.fromisoformat(items[0]["time"]).astimezone(TZ)
    if timelapse:
        intro_t, intro_p = "Toute la nuit en accéléré", f"{len(items)} étapes, du début au lever du soleil."
    else:
        intro_t = f"Making-of · {first.strftime('%Hh%M')} → {t.strftime('%Hh%M')}"
        intro_p = " · ".join(titres[:6])
    intro = tmp / "intro.png"
    make_card(intro, intro_t, intro_p, "", "reel", t.strftime("%Hh%M"))
    frames = [intro]
    for e in items:
        for key in (("shot",) if timelapse else ("card", "shot")):
            if e.get(key) and (out / e[key]).exists():
                frames.append(out / e[key])
    if timelapse and len(frames) == 1:                       # pas de captures : on prend les cartes
        frames += [out / e["card"] for e in items if e.get("card") and (out / e["card"]).exists()]
    for i, f in enumerate(frames):
        to_vertical(f, tmp / f"f{i:03d}.png")

    voice_txt = llm("Voici les étapes récentes de notre nuit :\n- " + "\n- ".join(titres) +
                    "\nÉcris une voix off de 3 phrases maximum (60 mots), à lire à voix haute, "
                    "sans emoji ni markdown.", 300) or ("Point d'étape. " + ". ".join(titres[:5]) + ".")
    wav = tmp / "voix.wav"
    has_voice = bool(shutil.which("espeak-ng")) and not timelapse and subprocess.run(
        ["espeak-ng", "-v", "fr", "-s", "155", "-w", str(wav), voice_txt]).returncode == 0

    per = 0.5 if timelapse else 2.5
    if has_voice:
        dur = float(sh("ffprobe", "-v", "error", "-show_entries", "format=duration",
                       "-of", "csv=p=0", str(wav)) or 0)
        per = max(per, (dur + 1) / len(frames))
    if not timelapse:
        per = min(per, 30 / len(frames))

    reel = out / "media" / "reels" / f"{'timelapse' if timelapse else 'reel'}-{stamp}.mp4"
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-framerate", f"1000/{int(per * 1000)}",
           "-i", str(tmp / "f%03d.png")]
    if has_voice:
        cmd += ["-i", str(wav), "-af", "apad", "-shortest", "-c:a", "aac"]
    cmd += ["-r", "30", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", str(reel)]
    subprocess.run(cmd, check=True)
    shutil.rmtree(tmp, ignore_errors=True)

    titre = "Timelapse de la nuit" if timelapse else f"Reel {first.strftime('%Hh%M')} → {t.strftime('%Hh%M')}"
    feed.append({"id": stamp, "time": t.isoformat(), "kind": "reel", "titre": titre, "post": voice_txt,
                 "iteration": "", "card": None, "shot": None, "video": str(reel.relative_to(out))})
    save_feed(out, feed)
    publish(titre, voice_txt, "", reel, prefix="🎬 ")
    print(f"[makingof] {reel}")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("post")
    p.add_argument("--kind", choices=["commit", "fail"], default="commit")
    p.add_argument("--out", type=Path, default=Path("out"))
    b = sub.add_parser("backfill")
    b.add_argument("--out", type=Path, default=Path("out"))
    r = sub.add_parser("reel")
    r.add_argument("--out", type=Path, default=Path("out"))
    r.add_argument("--timelapse", action="store_true")
    r.add_argument("--hours", type=float, default=float(os.getenv("REEL_HOURS", "2")))
    a = ap.parse_args()
    for d in ("cards", "shots", "reels"):
        (a.out / "media" / d).mkdir(parents=True, exist_ok=True)
    if a.cmd == "post":
        cmd_post(a.kind, a.out)
    elif a.cmd == "backfill":
        cmd_backfill(a.out)
    else:
        cmd_reel(a.out, a.timelapse, a.hours)


if __name__ == "__main__":
    main()
