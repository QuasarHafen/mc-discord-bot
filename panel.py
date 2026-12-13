"""Webpanel: Nachrichten und Embeds als Bot senden, bearbeiten und planen.

Gedacht für den Zugriff über Tailscale (tailscale serve). Zusätzlich Passwort-Login.
"""
import asyncio
import hashlib
import hmac
import logging
import os
import secrets
import time
from pathlib import Path

import discord
from aiohttp import web

import settings

log = logging.getLogger("mcbot.panel")
HTML_PATH = Path(__file__).parent / "panel.html"
SESSION_TTL = 7 * 24 * 3600
MAX_FAILS, FAIL_WINDOW = 10, 15 * 60


def embed_from(d: dict | None) -> discord.Embed | None:
    if not d:
        return None
    e = discord.Embed(title=(d.get("title") or None), description=(d.get("description") or None),
                      url=(d.get("url") or None))
    color = (d.get("color") or "").lstrip("#")
    if color:
        e.color = discord.Color(int(color, 16))
    if d.get("author"):
        e.set_author(name=d["author"])
    if d.get("footer"):
        e.set_footer(text=d["footer"])
    if d.get("image"):
        e.set_image(url=d["image"])
    if d.get("thumbnail"):
        e.set_thumbnail(url=d["thumbnail"])
    for f in (d.get("fields") or [])[:25]:
        if f.get("name") or f.get("value"):
            e.add_field(name=f.get("name") or "​", value=f.get("value") or "​",
                        inline=bool(f.get("inline")))
    if d.get("timestamp"):
        e.timestamp = discord.utils.utcnow()
    if not (len(e) or d.get("image") or d.get("thumbnail")):
        return None
    return e


def dict_from(e: discord.Embed) -> dict:
    return {
        "title": e.title or "", "description": e.description or "", "url": e.url or "",
        "color": f"#{e.color.value:06x}" if e.color else "",
        "author": e.author.name or "" if e.author else "",
        "footer": e.footer.text or "" if e.footer else "",
        "image": e.image.url or "" if e.image else "",
        "thumbnail": e.thumbnail.url or "" if e.thumbnail else "",
        "timestamp": bool(e.timestamp),
        "fields": [{"name": f.name, "value": f.value, "inline": f.inline} for f in e.fields],
    }


def preview(payload: dict) -> str:
    text = (payload.get("content") or "").strip()
    if not text and payload.get("embed"):
        text = "[Embed] " + (payload["embed"].get("title") or payload["embed"].get("description") or "")
    return text[:90]


class Panel:
    def __init__(self, bot, guild_id: int, password: str, port: int):
        self.bot, self.guild_id, self.password, self.port = bot, guild_id, password, port
        # Sitzungen überleben Neustarts; gespeichert wird nur ein Hash des Cookies
        self.sessions: dict[str, float] = self.store.data.setdefault("panel_sessions", {})
        self.fails: dict[str, list] = {}
        self.app = web.Application(middlewares=[self.guard], client_max_size=2 * 1024 * 1024)
        self.app.add_routes([
            web.get("/", self.page),
            web.post("/api/login", self.login),
            web.post("/api/logout", self.logout),
            web.get("/api/me", self.me),
            web.get("/api/status", self.status),
            web.get("/api/members", self.members),
            web.get("/api/channels", self.channels),
            web.get("/api/messages", self.messages),
            web.post("/api/send", self.send),
            web.post("/api/edit", self.edit),
            web.get("/api/scheduled", self.scheduled),
            web.post("/api/scheduled/delete", self.delete_scheduled),
            web.get("/api/log", self.audit_log),
            web.get("/api/settings", self.get_settings),
            web.post("/api/settings", self.save_settings),
            web.post("/api/settings/test", self.test_settings),
            web.post("/api/settings/reset", self.reset_settings),
            web.post("/api/restart", self.restart),
        ])

    @property
    def store(self):
        return self.bot.store

    async def start(self):
        runner = web.AppRunner(self.app, access_log=None)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", self.port).start()
        self.bot.loop.create_task(self.scheduler())
        log.info("Webpanel läuft auf Port %s", self.port)

    # ---------- Sicherheit ----------
    @staticmethod
    def client_ip(request) -> str:
        return (request.headers.get("X-Forwarded-For") or request.remote or "?").split(",")[0].strip()

    @staticmethod
    def hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    @staticmethod
    def who(request) -> str:
        return request.headers.get("Tailscale-User-Login") or "Panel"

    @web.middleware
    async def guard(self, request, handler):
        if request.method != "GET" and request.headers.get("X-Panel") != "1":
            return web.json_response({"error": "Ungültige Anfrage"}, status=403)
        if request.path not in ("/", "/api/login"):
            token = self.hash(request.cookies.get("panel", ""))
            if self.sessions.get(token, 0) < time.time():
                if self.sessions.pop(token, None):
                    self.store.save()
                return web.json_response({"error": "Nicht angemeldet"}, status=401)
        try:
            resp = await handler(request)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except discord.Forbidden:
            return web.json_response({"error": "Dem Bot fehlen in diesem Kanal Rechte"}, status=403)
        except discord.NotFound:
            return web.json_response({"error": "Nachricht oder Kanal nicht gefunden"}, status=404)
        except discord.HTTPException as e:
            return web.json_response({"error": f"Discord: {e.text or e}"}, status=400)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Frame-Options"] = "DENY"
        return resp

    async def page(self, request):
        return web.Response(text=HTML_PATH.read_text(encoding="utf-8"), content_type="text/html")

    async def login(self, request):
        ip = self.client_ip(request)
        count, first = self.fails.get(ip, [0, time.time()])
        if time.time() - first > FAIL_WINDOW:
            count, first = 0, time.time()
        if count >= MAX_FAILS:
            return web.json_response({"error": "Zu viele Versuche, bitte 15 Minuten warten"}, status=429)
        data = await request.json()
        if not hmac.compare_digest(str(data.get("password", "")).encode(), self.password.encode()):
            self.fails[ip] = [count + 1, first]
            await asyncio.sleep(1)
            log.warning("Fehlgeschlagener Panel-Login von %s", ip)
            return web.json_response({"error": "Falsches Passwort"}, status=401)
        self.fails.pop(ip, None)
        token = secrets.token_urlsafe(32)
        now = time.time()
        for t in [t for t, exp in self.sessions.items() if exp <= now]:
            del self.sessions[t]
        self.sessions[self.hash(token)] = now + SESSION_TTL
        self.store.save()
        resp = web.json_response({"ok": True})
        secure = request.secure or request.headers.get("X-Forwarded-Proto") == "https"
        resp.set_cookie("panel", token, max_age=SESSION_TTL, httponly=True, samesite="Strict", secure=secure)
        log.info("Panel-Login: %s (%s)", self.who(request), ip)
        return resp

    async def logout(self, request):
        self.sessions.pop(self.hash(request.cookies.get("panel", "")), None)
        self.store.save()
        resp = web.json_response({"ok": True})
        resp.del_cookie("panel")
        return resp

    # ---------- Daten ----------
    def guild(self) -> discord.Guild:
        g = self.bot.get_guild(self.guild_id)
        if not g:
            raise ValueError("Bot ist noch nicht verbunden")
        return g

    def channel(self, channel_id) -> discord.abc.Messageable:
        ch = self.guild().get_channel_or_thread(int(channel_id))
        if not isinstance(ch, (discord.TextChannel, discord.Thread, discord.VoiceChannel)):
            raise ValueError("Kanal nicht gefunden")
        return ch

    async def me(self, request):
        g = self.guild()
        user = self.bot.user
        roles = [{"id": str(r.id), "name": r.name, "color": f"#{r.color.value:06x}" if r.color.value else "",
                  "mentionable": r.mentionable}
                 for r in reversed(g.roles) if not r.is_default() and not r.is_bot_managed()]
        return web.json_response({"name": g.me.display_name, "avatar": user.display_avatar.url,
                                  "guild": g.name, "who": self.who(request), "roles": roles,
                                  "can_ping_all": g.me.guild_permissions.mention_everyone})

    async def status(self, request):
        """Letzter Server-Status aus der Status-Schleife des Bots (wird ca. jede Minute erneuert)."""
        info = getattr(self.bot, "last_info", {}) or {}
        players = [p for p in info.get("players", []) if isinstance(p, str)]
        return web.json_response({
            "known": bool(info), "online": bool(info.get("online")), "maintenance": bool(info.get("maintenance")),
            "count": info.get("count", len(players)), "max": info.get("max"), "players": players,
            "mspt": info.get("mspt"), "at": info.get("at"),
            "scheduled": len(self.store.data.get("scheduled", [])),
        })

    async def members(self, request):
        """Mitglieder für @-Erwähnungen. Ohne Members-Intent kennt der Bot nicht alle Mitglieder,
        daher: Discords Mitgliedersuche, verknüpfte Minecraft-Spieler und der Cache des Bots."""
        g = self.guild()
        q = request.query.get("q", "").strip().lower()[:32]
        found: dict[int, dict] = {}

        def add(uid, display, username, avatar, mc=None):
            if uid not in found and len(found) < 15:
                found[uid] = {"id": str(uid), "name": display, "user": username, "avatar": avatar, "mc": mc}

        links = {v["discord"]: v["name"] for v in self.store.data.get("links", {}).values()}
        for uid, mc in links.items():                       # verknüpfte Spieler zuerst
            m = g.get_member(uid)
            names = [mc.lower()] + ([m.display_name.lower(), m.name.lower()] if m else [])
            if not q or any(n.startswith(q) or q in n for n in names):
                if m:
                    add(uid, m.display_name, m.name, m.display_avatar.url, mc)
                else:
                    add(uid, mc, "", "", mc)
        if q:
            try:                                            # Discord-Suche nach Name/Nickname
                from discord.http import Route
                res = await self.bot.http.request(
                    Route("GET", "/guilds/{guild_id}/members/search", guild_id=g.id), params={"query": q, "limit": 10})
                for d in res:
                    u = d.get("user", {})
                    uid = int(u["id"])
                    if u.get("bot"):
                        continue
                    av = (f"https://cdn.discordapp.com/avatars/{uid}/{u['avatar']}.png?size=64" if u.get("avatar")
                          else "https://cdn.discordapp.com/embed/avatars/0.png")
                    add(uid, d.get("nick") or u.get("global_name") or u.get("username"), u.get("username", ""), av,
                        links.get(uid))
            except Exception as e:
                log.debug("Mitgliedersuche nicht möglich: %s", e)
        for m in g.members:                                 # was der Bot sonst kennt
            if m.bot:
                continue
            if not q or m.display_name.lower().startswith(q) or m.name.lower().startswith(q):
                add(m.id, m.display_name, m.name, m.display_avatar.url, links.get(m.id))
        return web.json_response(list(found.values()))

    async def channels(self, request):
        g = self.guild()
        out = []
        for ch in sorted(g.text_channels, key=lambda c: (c.category.position if c.category else -1, c.position)):
            perms = ch.permissions_for(g.me)
            if perms.view_channel and perms.send_messages:
                out.append({"id": str(ch.id), "name": ch.name,
                            "category": ch.category.name if ch.category else ""})
        return web.json_response(out)

    async def messages(self, request):
        """Nachrichten des Bots in einem Kanal, seitenweise (25 Treffer pro Seite).
        `before` = ID der ältesten bisher geladenen Nachricht, um weiter zurückzublättern."""
        ch = self.channel(request.query.get("channel", "0"))
        before = request.query.get("before")
        before_obj = discord.Object(id=int(before)) if before and before.isdigit() else None
        auto = {str(self.store.data.get("status_message_id")): "Statusnachricht",
                str(self.store.data.get("map_message_id")): "Kartenbild"}
        out, scanned, last_id = [], 0, None
        async for m in ch.history(limit=1000, before=before_obj):
            scanned += 1
            last_id = m.id
            if m.author.id != self.bot.user.id:
                continue
            out.append({"id": str(m.id), "content": m.content,
                        "embed": dict_from(m.embeds[0]) if m.embeds else None,
                        "attachments": len(m.attachments), "created": int(m.created_at.timestamp()),
                        "url": m.jump_url, "auto": auto.get(str(m.id), "")})
            if len(out) >= 25:
                break
        # Weiter blättern möglich, wenn die Seite voll war oder die Suche vorzeitig endete
        more = last_id is not None and (len(out) >= 25 or scanned >= 1000)
        return web.json_response({"items": out, "next": str(last_id) if more else None})

    # ---------- Senden / Bearbeiten ----------
    async def deliver(self, channel_id, payload: dict, message_id=None) -> discord.Message:
        ch = self.channel(channel_id)
        content = (payload.get("content") or "").strip() or None
        embed = embed_from(payload.get("embed"))
        if not content and not embed:
            raise ValueError("Die Nachricht ist leer")
        if content and len(content) > 2000:
            raise ValueError("Text ist länger als 2000 Zeichen")
        allow = bool(payload.get("mentions"))
        mentions = discord.AllowedMentions(everyone=allow, roles=allow, users=True)
        if message_id:
            msg = await ch.fetch_message(int(message_id))
            if msg.author.id != self.bot.user.id:
                raise ValueError("Es können nur Nachrichten des Bots bearbeitet werden")
            await msg.edit(content=content, embed=embed, allowed_mentions=mentions)
            return msg
        return await ch.send(content=content, embed=embed, allowed_mentions=mentions)

    def audit(self, action: str, channel_id, payload: dict, who: str, url: str = "", error: str = ""):
        ch = self.bot.get_channel(int(channel_id))
        entry = {"t": int(time.time()), "action": action, "channel": ch.name if ch else (str(channel_id) if channel_id else ""),
                 "who": who, "preview": preview(payload), "url": url, "error": error}
        logs = self.store.data.setdefault("panel_log", [])
        logs.insert(0, entry)
        del logs[100:]
        self.store.save()

    async def send(self, request):
        data = await request.json()
        payload = data.get("payload") or {}
        at = data.get("at")
        who = self.who(request)
        if at:
            at = int(at)
            if at <= time.time() + 5:
                raise ValueError("Der Zeitpunkt liegt in der Vergangenheit")
            self.channel(data["channel_id"])               # Kanal prüfen
            if not (payload.get("content") or "").strip() and not embed_from(payload.get("embed")):
                raise ValueError("Die Nachricht ist leer")
            item = {"id": secrets.token_hex(6), "channel_id": str(data["channel_id"]), "at": at,
                    "payload": payload, "who": who}
            self.store.data.setdefault("scheduled", []).append(item)
            self.audit("geplant", data["channel_id"], payload, who)
            return web.json_response({"ok": True, "scheduled": item["id"]})
        msg = await self.deliver(data["channel_id"], payload)
        self.audit("gesendet", data["channel_id"], payload, who, msg.jump_url)
        return web.json_response({"ok": True, "url": msg.jump_url})

    async def edit(self, request):
        data = await request.json()
        payload = data.get("payload") or {}
        msg = await self.deliver(data["channel_id"], payload, data["message_id"])
        self.audit("bearbeitet", data["channel_id"], payload, self.who(request), msg.jump_url)
        return web.json_response({"ok": True, "url": msg.jump_url})

    async def scheduled(self, request):
        items = sorted(self.store.data.get("scheduled", []), key=lambda s: s["at"])
        out = []
        for s in items:
            ch = self.bot.get_channel(int(s["channel_id"]))
            out.append({**s, "channel": ch.name if ch else s["channel_id"], "preview": preview(s["payload"])})
        return web.json_response(out)

    async def delete_scheduled(self, request):
        data = await request.json()
        items = self.store.data.get("scheduled", [])
        hit = next((s for s in items if s["id"] == data.get("id")), None)
        if not hit:
            raise ValueError("Geplante Nachricht nicht gefunden")
        items.remove(hit)
        self.audit("gelöscht (geplant)", hit["channel_id"], hit["payload"], self.who(request))
        return web.json_response({"ok": True})

    async def audit_log(self, request):
        return web.json_response(self.store.data.get("panel_log", []))

    # ---------- Einstellungen ----------
    async def get_settings(self, request):
        g = self.guild()
        me = g.me
        chans = []
        for ch in sorted(g.text_channels, key=lambda c: (c.category.position if c.category else -1, c.position)):
            p = ch.permissions_for(me)
            chans.append({"id": str(ch.id), "name": ch.name, "category": ch.category.name if ch.category else "",
                          "ok": p.view_channel and p.send_messages and p.embed_links,
                          "files": p.attach_files, "threads": p.create_public_threads})
        roles = [{"id": str(r.id), "name": r.name, "color": f"#{r.color.value:06x}" if r.color.value else "",
                  "assignable": r < me.top_role and not r.managed}
                 for r in reversed(g.roles) if not r.is_default() and not r.is_bot_managed()]
        return web.json_response({
            "schema": settings.schema(), "values": settings.current(), "overrides": sorted(settings.load()),
            "channels": chans, "roles": roles, "manage_roles": me.guild_permissions.manage_roles,
            "announce": settings.ANNOUNCE_KINDS, "weekdays": settings.WEEKDAYS,
            "restart_needed": settings.restart_needed,
        })

    async def save_settings(self, request):
        data = await request.json()
        changed = settings.save(data.get("values") or {})
        if changed:
            log.info("Einstellungen geändert von %s: %s", self.who(request), ", ".join(changed))
            self.audit("Einstellungen", 0, {"content": ", ".join(changed)}, self.who(request))
        return web.json_response({"ok": True, "changed": changed, "restart_needed": settings.restart_needed})

    async def test_settings(self, request):
        data = await request.json()
        vals = settings.merged(data.get("values") or {})
        return web.json_response({"ok": True, "message": await settings.test(str(data.get("what")), vals)})

    async def reset_settings(self, request):
        settings.reset()
        settings.restart_needed = True
        self.audit("Einstellungen zurückgesetzt", 0, {}, self.who(request))
        return web.json_response({"ok": True})

    async def restart(self, request):
        """Prozess beenden – Docker (restart: unless-stopped) startet den Bot sofort neu."""
        log.warning("Neustart über das Panel von %s", self.who(request))
        self.audit("Bot neu gestartet", 0, {}, self.who(request))
        self.store.save()

        async def bye():
            await asyncio.sleep(1)
            try:
                await self.bot.close()
            finally:
                os._exit(0)
        asyncio.get_running_loop().create_task(bye())
        return web.json_response({"ok": True})

    async def scheduler(self):
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            items = self.store.data.get("scheduled", [])
            due = [s for s in items if s["at"] <= time.time()]
            for s in due:
                items.remove(s)
                self.store.save()
                try:
                    msg = await self.deliver(s["channel_id"], s["payload"])
                    self.audit("gesendet (geplant)", s["channel_id"], s["payload"], s.get("who", "Panel"),
                               msg.jump_url)
                except Exception as e:
                    log.warning("Geplante Nachricht fehlgeschlagen: %s", e)
                    self.audit("fehlgeschlagen", s["channel_id"], s["payload"], s.get("who", "Panel"),
                               error=str(e))
            await asyncio.sleep(10)
