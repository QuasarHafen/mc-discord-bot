package dev.quasarhafen.spielzeit;

import java.nio.file.Path;
import java.time.LocalDate;
import java.time.ZoneId;
import java.util.HashMap;
import java.util.Map;
import java.util.Objects;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import net.fabricmc.api.DedicatedServerModInitializer;
import net.fabricmc.fabric.api.command.v2.CommandRegistrationCallback;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerLifecycleEvents;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import net.fabricmc.fabric.api.message.v1.ServerMessageEvents;
import net.fabricmc.fabric.api.networking.v1.ServerPlayConnectionEvents;
import net.fabricmc.loader.api.FabricLoader;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.server.network.ServerGamePacketListenerImpl;
import net.minecraft.world.level.storage.LevelResource;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * Zählt pro Spieler Gesamtzeit, AFK-Zeit, Tage und Sitzungen und schreibt alles nach
 * playtime/playtime.json im Serverordner. Der Discord-Bot liest diese Datei.
 */
public class KriesePlaytime implements DedicatedServerModInitializer {
	static final Logger LOG = LoggerFactory.getLogger("KriesePlaytime");
	private static final long SAVE_EVERY = TimeUnit.SECONDS.toNanos(30);
	/** Schutz gegen Ausreißer, z. B. wenn der Rechner im Ruhezustand war. */
	private static final long MAX_STEP = TimeUnit.MINUTES.toMillis(2);

	/** Wer gerade online ist, mit der letzten Eingabe. */
	private static final class Live {
		final ServerGamePacketListenerImpl handler;
		final PlaytimeData.Player data;
		long counted = System.nanoTime();   // bis hierhin ist die Zeit gezählt
		long active = counted;              // letzte Eingabe
		Object seen;                        // letzter Eingabezustand

		Live(ServerGamePacketListenerImpl handler, PlaytimeData.Player data) {
			this.handler = handler;
			this.data = data;
		}
	}

	/** Woran wir Eingaben erkennen. Die Position fehlt absichtlich, sonst hebeln Wasserströme AFK aus. */
	private record Activity(float pitch, float yaw, Object keys, int slot, int container, Object carried, int carriedCount) {}

	private final ExecutorService io = Executors.newSingleThreadExecutor(r -> {
		Thread t = new Thread(r, "KriesePlaytime-IO");
		t.setDaemon(true);
		return t;
	});
	private final Map<UUID, Live> live = new HashMap<>();
	private Config config;
	private ZoneId zone;
	private Storage storage;
	private PlaytimeData data;   // null, solange der Server nicht läuft
	private long lastSave;
	private int ticks;

	@Override
	public void onInitializeServer() {
		Path dir = FabricLoader.getInstance().getGameDir();
		config = Config.load(FabricLoader.getInstance().getConfigDir().resolve("krieseplaytime.json"), LOG);
		zone = config.zone(LOG);
		storage = new Storage(dir.resolve("playtime"), LOG);

		ServerLifecycleEvents.SERVER_STARTING.register(server -> start(server, dir));
		ServerLifecycleEvents.SERVER_STOPPING.register(server -> stop());
		ServerPlayConnectionEvents.JOIN.register((handler, sender, server) -> join(handler));
		ServerPlayConnectionEvents.DISCONNECT.register((handler, server) -> leave(handler));
		ServerTickEvents.END_SERVER_TICK.register(server -> {
			if (++ticks % 20 == 0) poll();
		});
		ServerMessageEvents.ALLOW_CHAT_MESSAGE.register((message, sender, params) -> {
			Live l = live.get(sender.getUUID());
			if (l != null) l.active = System.nanoTime();
			return true;
		});
		CommandRegistrationCallback.EVENT.register((dispatcher, context, selection) ->
				dispatcher.register(PlaytimeCommand.build(this)));
	}

	PlaytimeData data() {
		return data;
	}

	Config config() {
		return config;
	}

	LocalDate today() {
		return LocalDate.now(zone);
	}

	private void start(MinecraftServer server, Path dir) {
		PlaytimeData loaded;
		try {
			loaded = storage.load(today());
		} catch (Exception e) {
			// Lieber gar nicht zählen als vorhandene Daten überschreiben
			LOG.error("Spielzeiten konnten nicht geladen werden, die Mod bleibt aus", e);
			return;
		}
		if (loaded == null) {
			loaded = new PlaytimeData();
			Storage.importOld(loaded, dir, server.getWorldPath(LevelResource.ROOT), LOG);
		}
		loaded.afkAfter = Math.max(0, Math.round(config.afkNachMinuten * 60_000));
		loaded.timezone = zone.getId();
		data = loaded;
		save();
		LOG.info("KriesePlaytime aktiv: {} Spieler bekannt, AFK nach {} Minuten", data.players.size(), config.afkNachMinuten);
	}

	private void stop() {
		if (data == null) return;
		long now = System.currentTimeMillis();
		for (Live l : live.values()) {
			count(l, now);
			data.leave(l.data, now);
		}
		live.clear();
		save();
		data = null;
		io.shutdown();
		try {
			if (!io.awaitTermination(10, TimeUnit.SECONDS)) LOG.error("Speichern dauert zu lange, letzte Werte fehlen eventuell");
		} catch (InterruptedException e) {
			Thread.currentThread().interrupt();
		}
	}

	private void join(ServerGamePacketListenerImpl handler) {
		if (data == null) return;
		ServerPlayer player = handler.player;
		PlaytimeData.Player p = data.join(player.getUUID().toString(), player.getScoreboardName(), System.currentTimeMillis());
		live.put(player.getUUID(), new Live(handler, p));
		save();
	}

	private void leave(ServerGamePacketListenerImpl handler) {
		Live l = live.get(handler.player.getUUID());
		// Bei "von woanders eingeloggt" kann schon die neue Verbindung eingetragen sein
		if (data == null || l == null || l.handler != handler) return;
		live.remove(handler.player.getUUID());
		long now = System.currentTimeMillis();
		count(l, now);
		data.leave(l.data, now);
		save();
	}

	private void poll() {
		if (data == null || live.isEmpty()) return;
		long now = System.currentTimeMillis();
		boolean changed = false;
		for (Live l : live.values()) {
			boolean before = l.data.session.isAfk;
			Activity a = activity(l.handler.player);
			if (!Objects.equals(a, l.seen)) {
				l.seen = a;
				l.active = System.nanoTime();
			}
			count(l, now);
			changed |= before != l.data.session.isAfk;
		}
		if (changed || System.nanoTime() - lastSave > SAVE_EVERY) save();
	}

	private void count(Live l, long now) {
		long nano = System.nanoTime();
		long delta = TimeUnit.NANOSECONDS.toMillis(nano - l.counted);
		l.counted += TimeUnit.MILLISECONDS.toNanos(delta);   // Reste unter 1 ms nicht verlieren
		data.add(l.data, Math.min(delta, MAX_STEP), TimeUnit.NANOSECONDS.toMillis(nano - l.active), now, today());
	}

	private static Activity activity(ServerPlayer p) {
		// In Loren und Booten dreht sich die Blickrichtung von selbst mit
		float yaw = p.isPassenger() ? 0 : p.getYRot();
		var carried = p.containerMenu.getCarried();
		return new Activity(p.getXRot(), yaw, p.getLastClientInput(), p.getInventory().getSelectedSlot(),
				p.containerMenu.containerId, carried.getItem(), carried.getCount());
	}

	private void save() {
		lastSave = System.nanoTime();
		data.updatedAt = System.currentTimeMillis();
		String json = Storage.toJson(data);
		io.execute(() -> storage.write(json));
	}
}
