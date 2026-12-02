package com.higgsoft.jarvis

/**
 * The three spectra the desktop offers, with the same values.
 *
 * Gold is the default because that is what the Core Sphere ships as; the other
 * two are the same palettes the desktop switches to, so the phone and the
 * window can be set to match.
 */
data class Palette(
    val id: String,
    val label: String,
    val acc: Int,
    val hot: Int,
    val dim: Int,
    val ember: Int,
    val bg: Int,
)

private fun rgb(r: Int, g: Int, b: Int) = (0xFF shl 24) or (r shl 16) or (g shl 8) or b

object Palettes {
    val gold = Palette(
        id = "gold", label = "HIGGS GOLD",
        acc = rgb(255, 170, 60), hot = rgb(255, 235, 180),
        dim = rgb(150, 82, 20), ember = rgb(255, 110, 30), bg = rgb(10, 6, 2),
    )
    val cyan = Palette(
        id = "cyan", label = "ARC CYAN",
        acc = rgb(90, 216, 255), hot = rgb(210, 250, 255),
        dim = rgb(40, 120, 165), ember = rgb(60, 150, 255), bg = rgb(4, 7, 12),
    )
    val violet = Palette(
        id = "violet", label = "SYNAPSE VIOLET",
        acc = rgb(186, 110, 255), hot = rgb(255, 190, 250),
        dim = rgb(104, 54, 165), ember = rgb(255, 80, 200), bg = rgb(6, 4, 12),
    )

    /** What the sphere wears when the core is off or the machine is unreachable. */
    val offline = Palette(
        id = "offline", label = "OFFLINE",
        acc = rgb(120, 130, 140), hot = rgb(180, 190, 200),
        dim = rgb(60, 66, 72), ember = rgb(90, 96, 104), bg = rgb(6, 7, 8),
    )

    val all = listOf(gold, cyan, violet)

    fun byId(id: String?): Palette = all.firstOrNull { it.id == id } ?: gold
}
