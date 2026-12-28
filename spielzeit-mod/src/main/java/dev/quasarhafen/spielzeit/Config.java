package dev.quasarhafen.spielzeit;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.DateTimeException;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.List;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import org.slf4j.Logger;

/** config/krieseplaytime.json */
final class Config {
	private static final Gson GSON = new GsonBuilder().setPrettyPrinting().disableHtmlEscaping().create();

	/** Nach so vielen Minuten ohne Eingabe gilt jemand als AFK. 0 = AFK-Erkennung aus. */
	double afkNachMinuten = 5;
	/** Danach richtet sich, wann ein neuer Tag beginnt. */
	String zeitzone = "Europe/Berlin";
	/** Spieler, die in /spielzeit top nicht auftauchen (z. B. AFK-Bots). */
	List<String> ausblenden = new ArrayList<>();

	static Config load(Path file, Logger log) {
		Config c = null;
		try {
			if (Files.exists(file)) {
				c = GSON.fromJson(Files.readString(file), Config.class);
			} else {
				Files.createDirectories(file.getParent());
				Files.writeString(file, GSON.toJson(new Config()));
			}
		} catch (IOException | RuntimeException e) {
			log.error("{} ist fehlerhaft, es gelten die Standardwerte: {}", file, e.toString());
		}
		if (c == null) c = new Config();
		if (c.ausblenden == null) c.ausblenden = new ArrayList<>();
		return c;
	}

	ZoneId zone(Logger log) {
		try {
			return ZoneId.of(zeitzone);
		} catch (DateTimeException | NullPointerException e) {
			log.error("Unbekannte Zeitzone '{}', nutze Europe/Berlin", zeitzone);
			return ZoneId.of("Europe/Berlin");
		}
	}

	boolean hidden(String name) {
		return ausblenden.stream().anyMatch(n -> n != null && n.equalsIgnoreCase(name));
	}
}
