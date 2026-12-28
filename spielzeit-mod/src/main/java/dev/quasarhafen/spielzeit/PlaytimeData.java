package dev.quasarhafen.spielzeit;

import java.time.LocalDate;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/**
 * Inhalt von playtime/playtime.json und die reine Zähllogik (ohne Minecraft-Klassen).
 * Alle Zeiten sind Millisekunden. Diese Datei liest der Discord-Bot (playtime.py),
 * Feldnamen also nur zusammen mit dem Bot ändern.
 */
final class PlaytimeData {
	static final int KEEP_SESSIONS = 20;
	static final int KEEP_DAYS = 400;

	int version = 1;
	/** Wann zuletzt gespeichert wurde. Der Bot rechnet von hier aus bis jetzt weiter. */
	long updatedAt;
	/** Ab so viel Untätigkeit gilt jemand als AFK (0 = nie). */
	long afkAfter;
	String timezone = "";
	Map<String, Player> players = new TreeMap<>();

	static final class Player {
		String name;
		/** Gesamte Zeit inklusive AFK und übernommener Altzeit. */
		long total;
		long afk;
		/** Anteil von total, der beim ersten Start aus ChatMod oder Minecraft übernommen wurde. */
		long imported;
		long firstJoin;   // 0 = unbekannt
		long lastSeen;    // 0 = unbekannt
		int joins;
		/** Laufende Sitzung, null = offline. */
		Session session;
		/** Letzte Sitzungen, neueste zuletzt. */
		List<Session> sessions = new ArrayList<>();
		/** Datum -> [gesamt, afk]. */
		TreeMap<String, long[]> days = new TreeMap<>();
	}

	static final class Session {
		long start;
		long end;
		long total;
		long afk;
		boolean isAfk;
	}

	Player join(String uuid, String name, long now) {
		Player p = players.get(uuid);
		if (p == null) {
			p = new Player();
			p.firstJoin = now;
			players.put(uuid, p);
		}
		endSession(p, now);
		p.name = name;
		p.joins++;
		p.lastSeen = now;
		p.session = new Session();
		p.session.start = now;
		return p;
	}

	/**
	 * Zählt delta Millisekunden. idle = wie lange der Spieler schon nichts getan hat.
	 * Wird jemand AFK, zählt auch die Wartezeit bis dahin rückwirkend als AFK.
	 */
	void add(Player p, long delta, long idle, long now, LocalDate today) {
		Session s = p.session;
		if (s == null || delta < 0) return;
		p.lastSeen = now;
		p.total += delta;
		s.total += delta;
		p.days.computeIfAbsent(today.toString(), k -> new long[2])[0] += delta;

		boolean afk = afkAfter > 0 && idle >= afkAfter;
		if (afk) {
			long add = s.isAfk ? delta : Math.min(idle, s.total - s.afk);
			p.afk += add;
			s.afk += add;
			// Reicht die Wartezeit über Mitternacht zurück, gehört der Rest zu den Tagen davor
			LocalDate day = today;
			for (int i = 0; i < 3 && add > 0; i++, day = day.minusDays(1)) {
				long[] d = p.days.get(day.toString());
				if (d == null) continue;
				long part = Math.min(add, d[0] - d[1]);
				d[1] += part;
				add -= part;
			}
		}
		s.isAfk = afk;
	}

	void leave(Player p, long now) {
		if (p.session != null) p.lastSeen = now;
		endSession(p, now);
	}

	private static void endSession(Player p, long now) {
		Session s = p.session;
		if (s == null) return;
		p.session = null;
		s.end = now;
		s.isAfk = false;
		p.sessions.add(s);
		while (p.sessions.size() > KEEP_SESSIONS) p.sessions.removeFirst();
	}

	/**
	 * Nach dem Laden: fehlende Felder auffüllen, alte Tage löschen und Sitzungen schließen,
	 * die ein Absturz offen gelassen hat (Ende = letzte Speicherung).
	 */
	void repair(LocalDate today) {
		if (players == null) players = new TreeMap<>();
		players.values().removeIf(p -> p == null);
		String oldest = today.minusDays(KEEP_DAYS).toString();
		for (Player p : players.values()) {
			if (p.sessions == null) p.sessions = new ArrayList<>();
			if (p.days == null) p.days = new TreeMap<>();
			p.days.values().removeIf(d -> d == null || d.length != 2);
			p.days.headMap(oldest).clear();
			endSession(p, updatedAt);
		}
	}

	/** Zeit der letzten n Tage (heute zählt mit) als [gesamt, afk]; n = 0 heißt insgesamt. */
	static long[] sum(Player p, int n, LocalDate today) {
		if (n <= 0) return new long[] {p.total, p.afk};
		long[] out = new long[2];
		for (long[] d : p.days.tailMap(today.minusDays(n - 1).toString(), true).values()) {
			out[0] += d[0];
			out[1] += d[1];
		}
		return out;
	}

	static String format(long millis) {
		long min = millis / 60_000;
		long d = min / 1440, h = min / 60 % 24, m = min % 60;
		if (d > 0) return d + " T " + h + " Std";
		return h > 0 ? h + " Std " + m + " Min" : m + " Min";
	}
}
