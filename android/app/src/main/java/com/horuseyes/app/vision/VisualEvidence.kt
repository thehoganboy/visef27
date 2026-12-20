package com.horuseyes.app.vision

import java.nio.ByteBuffer
import kotlin.math.log2
import kotlin.math.sqrt

/** Visual evidence checks use a sampled luma grid plus full disparity validity counts. */
internal object VisualEvidence {
    fun visibleRgba(bytes: ByteBuffer, width: Int, height: Int, stride: Int, pixelStride: Int): Boolean {
        if (width <= 0 || height <= 0 || pixelStride < 4 || stride < width * pixelStride) return false
        val start = bytes.position()
        var lumaSum = 0
        var count = 0
        for (y in 0 until height step 16) {
            for (x in 0 until width step 16) {
                val i = start + y * stride + x * pixelStride
                if (i + 2 >= bytes.limit()) return false
                val r = bytes.get(i).toInt() and 255
                val g = bytes.get(i + 1).toInt() and 255
                val b = bytes.get(i + 2).toInt() and 255
                lumaSum += (77 * r + 150 * g + 29 * b) shr 8
                count++
            }
        }
        return lumaSum >= 6 * count && lumaSum <= 250 * count
    }

    private fun luma(rgb: Int): Int =
        (77 * (rgb shr 16 and 255) + 150 * (rgb shr 8 and 255) + 29 * (rgb and 255)) shr 8

    fun observable(pixels: IntArray, width: Int, height: Int): Boolean {
        if (width < 3 || height < 3 || pixels.size != width * height) return false
        val histogram = IntArray(256)
        var n = 0
        var sum = 0.0
        var squares = 0.0
        var lapSum = 0.0
        var lapSquares = 0.0
        var dark = 0
        var bright = 0
        for (y in 1 until height - 1 step 4) {
            for (x in 1 until width - 1 step 4) {
                val i = y * width + x
                val yValue = luma(pixels[i])
                val lap = luma(pixels[i - 1]) + luma(pixels[i + 1]) +
                    luma(pixels[i - width]) + luma(pixels[i + width]) - 4 * yValue
                n++
                histogram[yValue]++
                sum += yValue
                squares += yValue * yValue
                lapSum += lap
                lapSquares += lap * lap
                if (yValue < 10) dark++
                if (yValue > 248) bright++
            }
        }
        val mean = sum / n
        val deviation = sqrt((squares / n - mean * mean).coerceAtLeast(0.0))
        val lapVariance = lapSquares / n - (lapSum / n) * (lapSum / n)
        if (mean < 20 || dark > n * 0.50 || mean > 250 || bright > n * 0.35 ||
            (deviation < 2 && mean > 240)
        ) return false
        val wall = mean in 30.0..225.0 && deviation in 2.0..25.0 && lapVariance < 20
        if (wall) return true
        if (lapVariance < 15 && deviation > 25) return false
        val entropy = -histogram.sumOf { count ->
            if (count == 0) 0.0 else (count.toDouble() / n).let { it * log2(it) }
        }
        return !(entropy < 0.5 && lapVariance < 15 && deviation < 8)
    }

    fun error(depth: DepthResult): String? {
        val width = depth.width
        val height = depth.height
        if (width < 10 || height < 10 || depth.rawDisparity.size != width * height ||
            (!depth.distCm.isFinite() && !com.horuseyes.app.kinematics.HazardPolicy.nonmetric(depth)) || listOf("LEFT", "CENTER", "RIGHT").any { depth.sectorDists[it]?.isFinite() != true }
        ) return "INFERENCE_ERROR"

        val centerTop = (height * 0.20).toInt()
        val centerBottom = (height * 0.75).toInt()
        val corridorLeft = (width * 0.25).toInt()
        val corridorRight = (width * 0.75).toInt()
        val sectorLeft = (width * 0.04).toInt()
        val sectorWidth = ((width * 0.96).toInt() - sectorLeft) / 3
        val sectorCenter = (sectorLeft + sectorWidth) until (sectorLeft + sectorWidth * 2)
        var invalid = 0
        var centerInvalid = 0
        var corridorInvalid = 0
        for (i in depth.rawDisparity.indices) {
            val value = depth.rawDisparity[i]
            if (value.isFinite() && value > 0f) continue
            invalid++
            if (i / width in centerTop until centerBottom) {
                val x = i % width
                if (x in corridorLeft until corridorRight) corridorInvalid++
                if (x in sectorCenter) centerInvalid++
            }
        }
        if (invalid > depth.rawDisparity.size * 0.15) return "INFERENCE_ERROR"
        if (corridorInvalid > (centerBottom - centerTop) * (corridorRight - corridorLeft) * 0.20 ||
            centerInvalid > (centerBottom - centerTop) * sectorWidth * 0.20
        ) return "VISUAL_EVIDENCE"
        return null
    }
}
