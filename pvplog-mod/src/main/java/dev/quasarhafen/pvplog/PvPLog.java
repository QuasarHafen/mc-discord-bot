package dev.quasarhafen.pvplog;

import java.util.Locale;

import net.fabricmc.api.DedicatedServerModInitializer;
import net.fabricmc.fabric.api.command.v2.CommandRegistrationCallback;
import net.fabricmc.fabric.api.entity.event.v1.ServerLivingEntityEvents;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.damagesource.DamageSource;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.item.ItemStack;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * Schreibt jeden Treffer von Spieler zu Spieler als eine Zeile ins Server-Log:
 * <pre>PvP: Angreifer -> Opfer 4.50 minecraft:iron_sword</pre>
 * Schaden ist der tatsächlich erlittene Wert nach Rüstung (1.0 = ein halbes Herz).
 * Der Discord-Bot liest diese Zeilen aus latest.log.
 * Außerdem stellt der Mod den Admin-Befehl /kb bereit (siehe {@link AdminCommands}).
 */
public class PvPLog implements DedicatedServerModInitializer {
	private static final Logger LOG = LoggerFactory.getLogger("PvPLog");

	@Override
	public void onInitializeServer() {
		ServerLivingEntityEvents.AFTER_DAMAGE.register(PvPLog::afterDamage);
		CommandRegistrationCallback.EVENT.register((dispatcher, buildContext, selection) ->
				dispatcher.register(AdminCommands.build(LOG)));
		LOG.info("PvPLog aktiv: Treffer zwischen Spielern werden protokolliert, /kb ist bereit");
	}

	private static void afterDamage(LivingEntity entity, DamageSource source, float baseDamageTaken,
									float damageTaken, boolean blocked) {
		if (!(entity instanceof ServerPlayer victim)) return;
		if (!(source.getEntity() instanceof ServerPlayer attacker) || attacker == victim) return;
		if (damageTaken <= 0f) return;   // komplett geblockt (Schild) oder Rüstung hat alles geschluckt

		LOG.info("PvP: {} -> {} {} {}",
				attacker.getScoreboardName(),
				victim.getScoreboardName(),
				String.format(Locale.ROOT, "%.2f", damageTaken),
				weapon(source, attacker));
	}

	/** Projektil (Pfeil, Dreizack …) oder das Item in der Haupthand des Angreifers. */
	private static String weapon(DamageSource source, ServerPlayer attacker) {
		Entity direct = source.getDirectEntity();
		if (direct != null && direct != attacker) {
			return BuiltInRegistries.ENTITY_TYPE.getKey(direct.getType()).toString();
		}
		ItemStack hand = attacker.getMainHandItem();
		return hand.isEmpty() ? "hand" : BuiltInRegistries.ITEM.getKey(hand.getItem()).toString();
	}
}
