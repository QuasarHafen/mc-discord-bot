package dev.quasarhafen.pvplog;

import static net.minecraft.commands.Commands.argument;
import static net.minecraft.commands.Commands.literal;

import java.util.Arrays;

import com.mojang.brigadier.Command;
import com.mojang.brigadier.arguments.IntegerArgumentType;
import com.mojang.brigadier.arguments.StringArgumentType;
import com.mojang.brigadier.builder.LiteralArgumentBuilder;
import com.mojang.brigadier.context.CommandContext;
import com.mojang.brigadier.suggestion.SuggestionProvider;
import net.minecraft.ChatFormatting;
import net.minecraft.commands.CommandSourceStack;
import net.minecraft.commands.Commands;
import net.minecraft.commands.SharedSuggestionProvider;
import net.minecraft.network.chat.Component;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.server.permissions.PermissionCheck;
import net.minecraft.server.permissions.Permissions;
import org.slf4j.Logger;

/**
 * /kb – Admin-Befehle im Spiel. Der Mod prüft nur Rechte und Eingabe und schreibt den Befehl ins Log:
 * <pre>KB: Spielername restart 5 Update</pre>
 * Ausgeführt wird er vom Discord-Bot, der auch im Chat antwortet. Nur für OPs (Level 2).
 */
final class AdminCommands {
	private AdminCommands() {}

	private static final SuggestionProvider<CommandSourceStack> ONLINE = (ctx, builder) ->
			SharedSuggestionProvider.suggest(Arrays.asList(ctx.getSource().getServer().getPlayerNames()), builder);

	static LiteralArgumentBuilder<CommandSourceStack> build(Logger log) {
		Command<CommandSourceStack> fwd = ctx -> forward(ctx, log);
		return literal("kb")
				.requires(Commands.hasPermission(new PermissionCheck.Require(Permissions.COMMANDS_GAMEMASTER)))
				.executes(fwd)
				.then(literal("hilfe").executes(fwd))
				.then(literal("restart")
						.then(literal("abbrechen").executes(fwd))
						.then(argument("minuten", IntegerArgumentType.integer(0, 60)).executes(fwd)
								.then(argument("grund", StringArgumentType.greedyString()).executes(fwd))))
				.then(literal("ankuendigung")
						.then(argument("text", StringArgumentType.greedyString()).executes(fwd)))
				.then(literal("backup").executes(fwd))
				.then(literal("seen")
						.then(argument("spieler", StringArgumentType.word()).suggests(ONLINE).executes(fwd)))
				.then(literal("meldungen").executes(fwd))
				.then(literal("meldung")
						.then(argument("nummer", IntegerArgumentType.integer(1))
								.then(literal("erledigt").executes(fwd)
										.then(argument("antwort", StringArgumentType.greedyString()).executes(fwd)))))
				.then(literal("ort")
						.then(literal("loeschen")
								.then(argument("name", StringArgumentType.greedyString()).executes(fwd)))
						.then(argument("name", StringArgumentType.greedyString()).executes(fwd)))
				.then(literal("opfer")
						.then(literal("reset").executes(fwd)));
	}

	private static int forward(CommandContext<CommandSourceStack> ctx, Logger log) {
		CommandSourceStack src = ctx.getSource();
		ServerPlayer player = src.getPlayer();
		String who = player != null ? player.getScoreboardName() : "Konsole";
		String args = ctx.getInput().replaceFirst("^/?kb\\s*", "").replaceAll("[\\r\\n]+", " ").trim();
		log.info("KB: {} {}", who, args.isEmpty() ? "hilfe" : args);
		src.sendSuccess(() -> Component.literal("Wird ausgeführt …").withStyle(ChatFormatting.GRAY), false);
		return Command.SINGLE_SUCCESS;
	}
}
