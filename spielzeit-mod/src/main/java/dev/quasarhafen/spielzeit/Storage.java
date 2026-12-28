package dev.quasarhafen.spielzeit;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.time.LocalDate;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.stream.Stream;

import com.google.gson.Gson;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import org.slf4j.Logger;

/** Laden, Speichern und einmaliges Übernehmen der bisherigen Spielzeiten. */
final class Storage {
	private static final Gson GSON = new Gson();

	private final Path file;
	private final Path backup;
	private final Logger log;

	Storage(Path dir, Logger log) {
		this.file = dir.resolve("playtime.json");
		this.backup = dir.resolve("playtime.json.bak");
		this.log = log;
	}

	/** Gespeicherte Daten oder null, wenn es noch keine (lesbaren) gibt. */
	PlaytimeData load(LocalDate today) throws IOException {
		for (Path f : List.of(file, backup)) {
			if (!Files.exists(f)) continue;
			try {
				PlaytimeData d = GSON.fromJson(Files.readString(f), PlaytimeData.class);
				if (d == null) throw new IOException("Datei ist leer");
				d.repair(today);
				if (f.equals(file)) Files.copy(file, backup, StandardCopyOption.REPLACE_EXISTING);
				else log.warn("Spielzeiten aus der Sicherung {} geladen", backup);
				return d;
			} catch (RuntimeException | IOException e) {
				Path bad = f.resolveSibling(f.getFileName() + ".defekt-" + System.currentTimeMillis());
				log.error("{} ist nicht lesbar, verschoben nach {}", f, bad, e);
				Files.move(f, bad);
			}
		}
		return null;
	}

	static String toJson(PlaytimeData data) {
		return GSON.toJson(data);
	}

	/** Erst in eine Nebendatei, dann umbenennen: Der Bot liest so nie eine halbe Datei. */
	synchronized void write(String json) {
		try {
			Files.createDirectories(file.getParent());
			Path tmp = file.resolveSibling("playtime.json.tmp");
			Files.writeString(tmp, json, StandardCharsets.UTF_8);
			try {
				Files.move(tmp, file, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
			} catch (AtomicMoveNotSupportedException e) {
				Files.move(tmp, file, StandardCopyOption.REPLACE_EXISTING);
			}
		} catch (IOException e) {
			log.error("Spielzeiten konnten nicht gespeichert werden", e);
		}
	}

	/** Startwerte aus ChatMod und den Minecraft-Statistiken. Es zählt jeweils der größere Wert. */
	static void importOld(PlaytimeData data, Path serverDir, Path world, Logger log) {
		Map<String, String> names = new HashMap<>();
		if (read(serverDir.resolve("usercache.json"), log) instanceof JsonElement e && e.isJsonArray()) {
			for (JsonElement x : e.getAsJsonArray()) {
				try {
					JsonObject o = x.getAsJsonObject();
					names.put(o.get("uuid").getAsString().toLowerCase(Locale.ROOT), o.get("name").getAsString());
				} catch (RuntimeException ignored) {
					// einzelner kaputter Eintrag
				}
			}
		}

		if (read(world.resolve("chatmod_playerdata.json"), log) instanceof JsonElement e && e.isJsonObject()) {
			for (var x : e.getAsJsonObject().entrySet()) {
				if (!x.getValue().isJsonObject()) continue;
				JsonObject o = x.getValue().getAsJsonObject();
				PlaytimeData.Player p = player(data, x.getKey());
				take(p, number(o, "totalPlaytimeMillis"));
				p.firstJoin = number(o, "firstLoginTimeMillis");
				p.lastSeen = number(o, "lastLoginTimeMillis");
			}
		}

		for (Path dir : List.of(world.resolve("players").resolve("stats"), world.resolve("stats"))) {
			if (!Files.isDirectory(dir)) continue;
			try (Stream<Path> files = Files.list(dir)) {
				for (Path f : files.filter(x -> x.toString().endsWith(".json")).toList()) {
					if (!(read(f, log) instanceof JsonElement e) || !e.isJsonObject()) continue;
					JsonObject custom = child(child(e.getAsJsonObject(), "stats"), "minecraft:custom");
					long ticks = Math.max(number(custom, "minecraft:play_time"), number(custom, "minecraft:play_one_minute"));
					if (ticks > 0) take(player(data, f.getFileName().toString().replace(".json", "")), ticks * 50);
				}
			} catch (IOException e) {
				log.warn("Statistikordner {} nicht lesbar: {}", dir, e.toString());
			}
			break;
		}

		data.players.forEach((uuid, p) -> p.name = names.get(uuid));   // null, bis der Spieler wieder joint
		log.info("Bisherige Spielzeit von {} Spielern übernommen", data.players.size());
	}

	private static PlaytimeData.Player player(PlaytimeData data, String uuid) {
		return data.players.computeIfAbsent(uuid.toLowerCase(Locale.ROOT), k -> new PlaytimeData.Player());
	}

	private static void take(PlaytimeData.Player p, long millis) {
		p.total = p.imported = Math.max(p.total, millis);
	}

	private static JsonElement read(Path f, Logger log) {
		if (!Files.exists(f)) return null;
		try {
			return JsonParser.parseString(Files.readString(f));
		} catch (IOException | RuntimeException e) {
			log.warn("{} nicht lesbar: {}", f, e.toString());
			return null;
		}
	}

	private static JsonObject child(JsonObject o, String key) {
		return o.get(key) instanceof JsonObject c ? c : new JsonObject();
	}

	private static long number(JsonObject o, String key) {
		try {
			return o.has(key) ? Math.max(0, o.get(key).getAsLong()) : 0;
		} catch (RuntimeException e) {
			return 0;
		}
	}
}
