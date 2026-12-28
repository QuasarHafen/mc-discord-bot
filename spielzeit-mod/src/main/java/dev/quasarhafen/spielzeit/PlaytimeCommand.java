package dev.quasarhafen.spielzeit;

import static net.minecraft.commands.Commands.argument;
import static net.minecraft.commands.Commands.literal;

import java.time.LocalDate;
import java.util.Comparator;
import java.util.List;

import com.mojang.brigadier.Command;
import com.mojang.brigadier.arguments.StringArgumentType;
import com.mojang.brigadier.builder.LiteralArgumentBuilder;
import net.minecraft.ChatFormatting;
import net.minecraft.commands.CommandSourceStack;
import net.minecraft.commands.SharedSuggestionProvider;
import net.minecraft.network.chat.Component;
import net.minecraft.network.chat.MutableComponent;
import net.minecraft.server.level.ServerPlayer;

/** /spielzeit, /spielzeit SPIELER, /spielzeit top [heute|woche|monat] – für alle Spieler. */
final class PlaytimeCommand {
	private PlaytimeCommand() {}

	static LiteralArgumentBuilder<CommandSourceStack> build(KriesePlaytime mod) {
		return literal("spielzeit")
				.executes(ctx -> {
					ServerPlayer self = ctx.getSource().getPlayer();
					return self == null ? top(mod, ctx.getSource(), 0, "insgesamt")
							: show(mod, ctx.getSource(), self.getScoreboardName());
				})
				.then(literal("top")
						.executes(ctx -> top(mod, ctx.getSource(), 0, "insgesamt"))
						.then(literal("heute").executes(ctx -> top(mod, ctx.getSource(), 1, "heute")))
						.then(literal("woche").executes(ctx -> top(mod, ctx.getSource(), 7, "letzte 7 Tage")))
						.then(literal("monat").executes(ctx -> top(mod, ctx.getSource(), 30, "letzte 30 Tage"))))
				.then(argument("spieler", StringArgumentType.word())
						.suggests((ctx, builder) -> SharedSuggestionProvider.suggest(
								visible(mod).stream().map(p -> p.name), builder))
						.executes(ctx -> show(mod, ctx.getSource(), StringArgumentType.getString(ctx, "spieler"))));
	}

	private static List<PlaytimeData.Player> visible(KriesePlaytime mod) {
		if (mod.data() == null) return List.of();
		return mod.data().players.values().stream()
				.filter(p -> p.name != null && !mod.config().hidden(p.name)).toList();
	}

	private static int show(KriesePlaytime mod, CommandSourceStack src, String name) {
		PlaytimeData.Player p = mod.data() == null ? null : mod.data().players.values().stream()
				.filter(x -> name.equalsIgnoreCase(x.name)).findFirst().orElse(null);
		if (p == null) {
			src.sendFailure(Component.literal("Keine Spielzeit für " + name + " erfasst."));
			return 0;
		}
		LocalDate today = mod.today();
		MutableComponent out = Component.literal("⏱ " + p.name).withStyle(ChatFormatting.GOLD);
		line(out, "Gesamt", PlaytimeData.sum(p, 0, today));
		line(out, "Heute", PlaytimeData.sum(p, 1, today));
		line(out, "7 Tage", PlaytimeData.sum(p, 7, today));
		if (p.session != null) line(out, "Sitzung", new long[] {p.session.total, p.session.afk});
		src.sendSuccess(() -> out, false);
		return Command.SINGLE_SUCCESS;
	}

	private static void line(MutableComponent out, String label, long[] time) {
		out.append(Component.literal("\n" + label + ": ").withStyle(ChatFormatting.GRAY));
		out.append(Component.literal(PlaytimeData.format(time[0])).withStyle(ChatFormatting.WHITE));
		if (time[1] >= 60_000) {
			out.append(Component.literal(" (davon AFK " + PlaytimeData.format(time[1]) + ")").withStyle(ChatFormatting.DARK_GRAY));
		}
	}

	private static int top(KriesePlaytime mod, CommandSourceStack src, int days, String label) {
		LocalDate today = mod.today();
		record Row(String name, long time) {}
		List<Row> rows = visible(mod).stream()
				.map(p -> new Row(p.name, PlaytimeData.sum(p, days, today)[0]))
				.filter(r -> r.time >= 60_000)
				.sorted(Comparator.comparingLong(Row::time).reversed()).limit(10).toList();
		MutableComponent out = Component.literal("⏱ Spielzeit " + label).withStyle(ChatFormatting.GOLD);
		if (rows.isEmpty()) out.append(Component.literal("\nNoch nichts erfasst.").withStyle(ChatFormatting.GRAY));
		for (int i = 0; i < rows.size(); i++) {
			out.append(Component.literal("\n" + (i + 1) + ". ").withStyle(ChatFormatting.GRAY));
			out.append(Component.literal(rows.get(i).name + " ").withStyle(ChatFormatting.WHITE));
			out.append(Component.literal(PlaytimeData.format(rows.get(i).time)).withStyle(ChatFormatting.YELLOW));
		}
		src.sendSuccess(() -> out, false);
		return Command.SINGLE_SUCCESS;
	}
}
