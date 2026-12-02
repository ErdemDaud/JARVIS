package com.higgsoft.jarvis

import android.graphics.Canvas
import android.graphics.Paint
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.exp
import kotlin.math.hypot
import kotlin.math.min
import kotlin.math.pow
import kotlin.math.sin
import kotlin.math.sqrt
import kotlin.random.Random

/**
 * The Core Sphere, as it runs on the desktop.
 *
 * This is a port of ui/assets/sphere.js rather than something new: the same
 * four circuit shells, thirty ring arcs orbiting in their own planes, radial
 * spokes, a counter-spinning core and a retrograde halo, each in its own
 * rotation group. Keeping the construction identical is the point — the phone
 * is meant to look like the same machine, not a version of it.
 *
 * Two things differ, both because this is a phone. The emitter count is lower
 * (a handful of thousand points is a lot of work for a battery), and points are
 * drawn in batches by brightness through Canvas.drawPoints rather than one at a
 * time, which turns thousands of draw calls into a couple of dozen.
 */
class Sphere(private val quality: Float = 0.45f) {

    // ── one emitter ────────────────────────────────────────────────────
    private class Pt(
        val dx: Float, val dy: Float, val dz: Float,   // unit direction
        val r: Float,                                   // radius
        val size: Float,
        val alpha: Float,
        val hot: Float,
        val tw: Float,                                  // twinkle phase
        val fl: Float,                                  // flicker rate
        val group: Int,
        val bx: Float, val by: Float, val bz: Float,    // boot origin
    )

    private class Group(val ax: Float, val ay: Float, val az: Float, val w: Float) {
        var ang: Float = Random.nextFloat() * 6.28f
        val m = FloatArray(9)
    }

    private val rnd = Random(System.nanoTime())
    private val pts = ArrayList<Pt>()
    private val groups = ArrayList<Group>()
    private val ripples = ArrayList<FloatArray>()   // [phase, strength]

    private var rot = identity()
    private var axis = floatArrayOf(0f, 1f, 0f)
    private var axisTarget = randAxis()
    private var axisT = 0f
    private var speed = 0f
    private var agitation = 0f
    private var env = 0.15f
    private var waveAcc = 0f

    var t = 0f; private set
    var bootT = 0f; private set
    var booting = true; private set
    var mode: String = "boot"
    var spin: String = "calm"
    var theme: Palette = Palettes.gold

    /**
     * Screen pixels per density-independent pixel.
     *
     * Point sizes below are chosen in dp. Without this they would be raw
     * pixels, which on a 450 dpi phone makes every emitter about half a dp
     * across — drawn, but far too small to see.
     */
    var density: Float = 1f

    /**
     * How loud the microphone is right now, 0..1.
     *
     * The desktop feeds the sphere its analyser bands; the phone has only a
     * single loudness figure from the recogniser, which is enough to make the
     * orbits react to a voice rather than merely spin.
     */
    var level: Float = 0f

    private val paint = Paint().apply {
        isAntiAlias = true
        strokeCap = Paint.Cap.ROUND
    }

    init { build() }

    // ── construction, following the desktop exactly ────────────────────
    private fun randAxis(): FloatArray {
        val d = dir()
        return floatArrayOf(d[0], d[1], d[2])
    }

    private fun dir(): FloatArray {
        var x: Float; var y: Float; var z: Float; var d: Float
        do {
            x = rnd.nextFloat() * 2 - 1
            y = rnd.nextFloat() * 2 - 1
            z = rnd.nextFloat() * 2 - 1
            d = x * x + y * y + z * z
        } while (d > 1f || d < 0.01f)
        val m = sqrt(d)
        return floatArrayOf(x / m, y / m, z / m)
    }

    /** An orthonormal pair spanning the plane whose normal is n. */
    private fun tangents(n: FloatArray): Pair<FloatArray, FloatArray> {
        val a = if (abs(n[1]) < 0.9f) floatArrayOf(0f, 1f, 0f) else floatArrayOf(1f, 0f, 0f)
        var u = floatArrayOf(
            n[1] * a[2] - n[2] * a[1],
            n[2] * a[0] - n[0] * a[2],
            n[0] * a[1] - n[1] * a[0],
        )
        val m = sqrt(u[0] * u[0] + u[1] * u[1] + u[2] * u[2])
        u = floatArrayOf(u[0] / m, u[1] / m, u[2] / m)
        val v = floatArrayOf(
            n[1] * u[2] - n[2] * u[1],
            n[2] * u[0] - n[0] * u[2],
            n[0] * u[1] - n[1] * u[0],
        )
        return u to v
    }

    private var current = 0

    private fun newGroup(ax: FloatArray, w: Float): Int {
        groups.add(Group(ax[0], ax[1], ax[2], w))
        return groups.size - 1
    }

    private fun addPt(x: Float, y: Float, z: Float, size: Float, alpha: Float, hot: Float) {
        val m = hypot(hypot(x, y), z).let { if (it == 0f) 1f else it }
        val b = dir()
        val far = 3f + rnd.nextFloat() * 4f
        pts.add(
            Pt(
                x / m, y / m, z / m, m, size, alpha, hot,
                rnd.nextFloat() * 6.28f, 0.4f + rnd.nextFloat() * 0.6f, current,
                b[0] * far, b[1] * far, b[2] * far,
            )
        )
    }

    private fun scaled(n: Int) = (n * quality).toInt().coerceAtLeast(1)

    private fun build() {
        // Circuit patches on four shells, alternating direction so adjacent
        // shells slide against each other.
        val shells = floatArrayOf(0.58f, 0.76f, 0.9f, 1.0f)
        shells.forEachIndexed { si, radius ->
            current = newGroup(randAxis(), (0.28f + rnd.nextFloat() * 0.3f) * (if (si % 2 == 1) -1f else 1f))
            val patches = scaled(26 - si * 3)
            repeat(patches) {
                val n = dir()
                val (u, v) = tangents(n)
                val spread = 0.10f + rnd.nextFloat() * 0.22f
                val count = scaled(14 + (rnd.nextFloat() * 22).toInt())
                repeat(count) {
                    // Snapped to a grid on the tangent plane — reads as etching.
                    val gu = (Math.round((rnd.nextFloat() * 2 - 1) * 4) / 4f) * spread
                    val gv = (Math.round((rnd.nextFloat() * 2 - 1) * 4) / 4f) * spread
                    val x = n[0] + u[0] * gu + v[0] * gv
                    val y = n[1] + u[1] * gu + v[1] * gv
                    val z = n[2] + u[2] * gu + v[2] * gv
                    val m = hypot(hypot(x, y), z)
                    addPt(
                        x / m * radius, y / m * radius, z / m * radius,
                        0.9f + rnd.nextFloat() * 1.4f,
                        0.35f + rnd.nextFloat() * 0.5f,
                        rnd.nextFloat() * 0.5f,
                    )
                }
            }
        }

        // Ring arcs, each orbiting in its own plane about its own normal.
        repeat(scaled(30).coerceAtLeast(12)) {
            val n = dir()
            val (u, v) = tangents(n)
            current = newGroup(n, (0.45f + rnd.nextFloat() * 0.85f) * (if (rnd.nextFloat() < 0.5f) -1f else 1f))
            val radius = 0.5f + rnd.nextFloat() * 0.52f
            val a0 = rnd.nextFloat() * 6.28f
            val span = 0.5f + rnd.nextFloat() * 2.4f
            val count = (span * 34 * quality).toInt().coerceAtLeast(6)
            val w = 0.008f + rnd.nextFloat() * 0.02f
            val bright = rnd.nextFloat() < 0.35f
            repeat(count) { i ->
                val th = a0 + (i.toFloat() / count) * span
                val cx = cos(th); val sx = sin(th)
                val x = (u[0] * cx + v[0] * sx) * radius + n[0] * (rnd.nextFloat() - 0.5f) * w * 8
                val y = (u[1] * cx + v[1] * sx) * radius + n[1] * (rnd.nextFloat() - 0.5f) * w * 8
                val z = (u[2] * cx + v[2] * sx) * radius + n[2] * (rnd.nextFloat() - 0.5f) * w * 8
                addPt(x, y, z, if (bright) 1.2f else 0.8f, if (bright) 0.75f else 0.4f, if (bright) 0.75f else 0.3f)
            }
        }

        // Radial spokes.
        current = newGroup(randAxis(), 0.2f)
        repeat(scaled(16).coerceAtLeast(8)) {
            val n = dir()
            val count = scaled(10 + (rnd.nextFloat() * 14).toInt()).coerceAtLeast(4)
            val r0 = 0.16f + rnd.nextFloat() * 0.2f
            val r1 = 0.7f + rnd.nextFloat() * 0.32f
            repeat(count) { i ->
                val r = r0 + (i.toFloat() / count) * (r1 - r0)
                addPt(n[0] * r, n[1] * r, n[2] * r, 0.8f, 0.5f, 0.45f)
            }
        }

        // Dense core, fast counter-spin.
        current = newGroup(randAxis(), -0.9f)
        repeat(scaled(190).coerceAtLeast(60)) {
            val n = dir()
            val r = 0.05f + rnd.nextFloat().pow(1.6f) * 0.2f
            addPt(n[0] * r, n[1] * r, n[2] * r, 1.1f + rnd.nextFloat(), 0.6f + rnd.nextFloat() * 0.4f, 0.85f)
        }

        // Sparse halo embers, slow retrograde.
        current = newGroup(randAxis(), -0.16f)
        repeat(scaled(130).coerceAtLeast(40)) {
            val n = dir()
            val r = 1.04f + rnd.nextFloat() * 0.22f
            addPt(n[0] * r, n[1] * r, n[2] * r, 0.7f, 0.16f + rnd.nextFloat() * 0.22f, 0.5f)
        }
    }

    val emitterCount: Int get() = pts.size

    // ── behaviour ──────────────────────────────────────────────────────
    fun pulse(strength: Float) {
        ripples.add(floatArrayOf(0f, strength))
        agitation = min(2f, agitation + strength)
        axisTarget = randAxis()
        speed = min(3f, speed + strength * 1.1f)
    }

    fun finishBoot() { booting = false }

    private fun rate(): Float = when (mode) {
        "boot" -> 0.5f
        "listening" -> 1.8f
        "thinking" -> 1.0f
        "speaking" -> 1.5f
        "offline" -> 9f
        else -> 3.4f
    }

    private fun spinBase(): Float = when (spin) {
        "tumble" -> 1.15f
        "drift" -> 0.22f
        else -> 0.5f
    }

    private fun modeEnv(): Float = when (mode) {
        "listening" -> 0.55f
        "thinking" -> 0.85f
        "speaking" -> 0.7f
        "offline" -> 0.05f
        else -> 0.15f
    }

    fun step(dt: Float) {
        t += dt
        bootT = if (booting) min(1f, bootT + dt / 2.6f) else 1f
        if (booting && bootT >= 1f) booting = false

        waveAcc += dt
        if (waveAcc > rate()) {
            waveAcc = 0f
            pulse(0.35f + rnd.nextFloat() * 0.4f)
        }

        axisT += dt
        if (axisT > 5 + rnd.nextFloat() * 3) {
            axisT = 0f
            axisTarget = randAxis()
        }
        val ease = 1 - exp(-dt * 0.7f)
        var ax = axis[0] + (axisTarget[0] - axis[0]) * ease
        var ay = axis[1] + (axisTarget[1] - axis[1]) * ease
        var az = axis[2] + (axisTarget[2] - axis[2]) * ease
        val am = hypot(hypot(ax, ay), az).let { if (it == 0f) 1f else it }
        ax /= am; ay /= am; az /= am
        axis = floatArrayOf(ax, ay, az)

        val cruise = if (booting) 3.2f else spinBase() * (if (mode == "thinking") 1.8f else 1f) *
            (if (mode == "offline") 0.25f else 1f)
        speed += (cruise - speed) * (1 - exp(-dt * 0.8f))
        rot = rotateAbout(rot, axis, speed * 0.22f * dt)

        agitation *= 0.35f.pow(dt)
        env = modeEnv() + agitation + level * 0.7f

        val mob = (1 + env * 0.9f) * (if (booting) 2.2f else 1f)
        for (g in groups) {
            g.ang += g.w * mob * dt
            val c = cos(g.ang); val s = sin(g.ang); val t1 = 1 - c
            val x = g.ax; val y = g.ay; val z = g.az
            g.m[0] = t1 * x * x + c;      g.m[1] = t1 * x * y - s * z; g.m[2] = t1 * x * z + s * y
            g.m[3] = t1 * x * y + s * z;  g.m[4] = t1 * y * y + c;     g.m[5] = t1 * y * z - s * x
            g.m[6] = t1 * x * z - s * y;  g.m[7] = t1 * y * z + s * x; g.m[8] = t1 * z * z + c
        }

        var i = ripples.size - 1
        while (i >= 0) {
            ripples[i][0] += dt * 2.4f
            if (ripples[i][0] > 2.4f) ripples.removeAt(i)
            i--
        }
    }

    /** Drag the sphere with a finger, the way the desktop lets you grab it. */
    fun drag(dx: Float, dy: Float) {
        rot = rotateAbout(rot, floatArrayOf(0f, 1f, 0f), dx * 0.008f)
        rot = rotateAbout(rot, floatArrayOf(1f, 0f, 0f), dy * 0.008f)
    }

    // ── drawing ────────────────────────────────────────────────────────
    // Points are bucketed by brightness so the whole sphere costs a couple of
    // dozen drawPoints calls instead of several thousand drawCircle ones.
    private val buckets = Array(BUCKETS) { FloatArray(0) }
    private val counts = IntArray(BUCKETS)

    fun draw(canvas: Canvas, w: Float, h: Float) {
        val cx = w / 2f
        val cy = h / 2f
        val rad = min(w, h) * 0.36f
        val offline = mode == "offline"
        val pal = if (offline) Palettes.offline else theme
        val fade = bootT * (if (offline) 0.6f else 1f)
        val bootEase = 1 - (1 - bootT).pow(3)

        for (b in 0 until BUCKETS) {
            if (buckets[b].size < pts.size * 2) buckets[b] = FloatArray(pts.size * 2)
            counts[b] = 0
        }

        val foc = 3.1f
        val wob = env

        for (p in pts) {
            var rr = p.r
            if (wob > 0.03f) {
                rr += (sin(t * 3.1f + p.tw + p.dy * 5.2f) * 0.018f +
                    sin(t * 6.7f + p.tw * 2.3f) * 0.008f) * wob
            }
            for (rp in ripples) {
                val dphase = rp[0] - (1 - (p.dz * 0.5f + 0.5f)) * 1.1f
                if (dphase > 0 && dphase < 1) rr += sin(dphase * Math.PI.toFloat()) * 0.05f * rp[1]
            }

            var bx = p.dx * rr; var by = p.dy * rr; var bz = p.dz * rr
            val g = groups[p.group].m
            val gx = g[0] * bx + g[1] * by + g[2] * bz
            val gy = g[3] * bx + g[4] * by + g[5] * bz
            val gz = g[6] * bx + g[7] * by + g[8] * bz
            bx = gx; by = gy; bz = gz

            if (booting) {
                val e = min(1f, bootEase * 1.15f)
                bx = p.bx + (bx - p.bx) * e
                by = p.by + (by - p.by) * e
                bz = p.bz + (bz - p.bz) * e
            }

            val x = rot[0] * bx + rot[1] * by + rot[2] * bz
            val y = rot[3] * bx + rot[4] * by + rot[5] * bz
            val z = rot[6] * bx + rot[7] * by + rot[8] * bz

            val pers = foc / (foc - z * 0.9f)
            val sx = cx + x * rad * pers
            val sy = cy - y * rad * pers
            if (sx < -20 || sx > w + 20 || sy < -20 || sy > h + 20) continue

            val depth = (z + 1.3f) / 2.6f
            val flick = p.alpha *
                (0.75f + 0.25f * sin(t * (2 + p.fl * 3) + p.tw)) *
                (0.9f + wob * 0.35f * sin(t * 7 + p.tw * 3))
            val alpha = (flick * (0.34f + depth * 0.82f) * fade).coerceIn(0f, 1f)
            if (alpha < 0.03f) continue

            val bucket = ((alpha * (BUCKETS - 1)).toInt()).coerceIn(0, BUCKETS - 1)
            val idx = counts[bucket] * 2
            buckets[bucket][idx] = sx
            buckets[bucket][idx + 1] = sy
            counts[bucket]++
        }

        for (b in 0 until BUCKETS) {
            if (counts[b] == 0) continue
            val level = (b + 0.5f) / BUCKETS
            // Brighter points sit closer to the hot colour, as on the desktop.
            paint.color = mix(pal.dim, pal.acc, pal.hot, level)
            // A gentle curve rather than a raised floor: this lifts the faint
            // emitters into view without flattening the depth they carry.
            paint.alpha = (level.pow(0.72f) * 255).toInt().coerceIn(30, 255)
            paint.strokeWidth = (1.5f + level * 2.3f) * density
            canvas.drawPoints(buckets[b], 0, counts[b] * 2, paint)
        }
    }

    private fun mix(dim: Int, acc: Int, hot: Int, level: Float): Int {
        val (a, b, tt) = if (level < 0.55f) Triple(dim, acc, level / 0.55f)
        else Triple(acc, hot, (level - 0.55f) / 0.45f)
        val r = lerp((a shr 16) and 255, (b shr 16) and 255, tt)
        val g = lerp((a shr 8) and 255, (b shr 8) and 255, tt)
        val bl = lerp(a and 255, b and 255, tt)
        return (0xFF shl 24) or (r shl 16) or (g shl 8) or bl
    }

    private fun lerp(a: Int, b: Int, t: Float) = (a + (b - a) * t).toInt().coerceIn(0, 255)

    companion object {
        private const val BUCKETS = 14

        private fun identity() = floatArrayOf(1f, 0f, 0f, 0f, 1f, 0f, 0f, 0f, 1f)

        /** Rotate matrix m about a unit axis by `ang` radians (Rodrigues). */
        private fun rotateAbout(m: FloatArray, axis: FloatArray, ang: Float): FloatArray {
            val c = cos(ang); val s = sin(ang); val t = 1 - c
            val x = axis[0]; val y = axis[1]; val z = axis[2]
            val r = floatArrayOf(
                t * x * x + c, t * x * y - s * z, t * x * z + s * y,
                t * x * y + s * z, t * y * y + c, t * y * z - s * x,
                t * x * z - s * y, t * y * z + s * x, t * z * z + c,
            )
            val out = FloatArray(9)
            for (i in 0 until 3) for (j in 0 until 3) {
                var sum = 0f
                for (k in 0 until 3) sum += r[i * 3 + k] * m[k * 3 + j]
                out[i * 3 + j] = sum
            }
            return out
        }
    }
}
