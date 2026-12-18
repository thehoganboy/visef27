package com.horuseyes.app.research

import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.Assert.*
import org.junit.Test

class InertialGeometryTest {
    private fun JsonObject.array(key: String)=getAsJsonArray(key).map { it.asDouble }.toDoubleArray()
    private fun equal(a: DoubleArray,b: DoubleArray) { assertArrayEquals(a,b,1e-6) }
    private fun sample(t: Double,u: Double?=.001)=ImuSample(t,doubleArrayOf(1.0,0.0,0.0,0.0),doubleArrayOf(0.0,0.0,-9.80665),null,null,"SIMULATED","SIM","SIMULATED",u)
    @Test fun sharedMathAndAlignment() {
        val document=javaClass.getResourceAsStream("/he006_geometry_cases.json")!!.bufferedReader().use { JsonParser.parseReader(it).asJsonObject }
        for (element in document.getAsJsonArray("cases")) {
            val case=element.asJsonObject; val r=case.getAsJsonObject("input"); val expected=case["expected"]
            when(case["kind"].asString) {
                "ground" -> {
                    val out=InertialGeometry.ground(r.array("k"),r.array("gravity"),r.array("pixel"),r["height"].asDouble,r.array("bounds"),
                        r["contact"].asBoolean,r["calibrated"].asBoolean,r["transform_valid"].asBoolean,r["rectified"].asBoolean,r["imu_valid"].asBoolean,r["sync"].asString)
                    val e=expected.asJsonObject; assertEquals(case["id"].asString,e["status"].asString,out.status)
                    assertEquals(if(e["reason"].isJsonNull) null else e["reason"].asString,out.reason)
                    if (!e["optical_m"].isJsonNull) {
                        assertEquals(e["optical_m"].asDouble,out.optical!!,1e-6); assertEquals(e["ray_m"].asDouble,out.ray!!,1e-6)
                        assertEquals(e["horizontal_m"].asDouble,out.horizontal!!,1e-6); equal(e.array("bounds_m"),out.bounds!!)
                    }
                }
                "slerp" -> equal(expected.asJsonArray.map { it.asDouble }.toDoubleArray(),InertialGeometry.slerp(r.array("a"),r.array("b"),r["t"].asDouble))
                "warp" -> equal(expected.asJsonArray.map { it.asDouble }.toDoubleArray(),InertialGeometry.warp(r.array("k1"),r.array("k2"),r.array("q1"),r.array("q2"),r.array("pixel")))
                "map" -> equal(expected.asJsonArray.map { it.asDouble }.toDoubleArray(),InertialGeometry.map(r.getAsJsonArray("matrix").flatMap { it.asJsonArray.map { v -> v.asDouble } }.toDoubleArray(),r.array("pixel")))
            }
        }
        for (element in document.getAsJsonArray("alignment")) {
            val r=element.asJsonObject; val b=ImuBuffer(); val lease=b.start()
            val u=if(r["uncertainty"].isJsonNull) null else r["uncertainty"].asDouble
            for(t in r.getAsJsonArray("times")) b.append(sample(t.asDouble,u),lease)
            assertEquals(r["expected"].asString,b.at(r["query"].asDouble,r["base"].asString,r["clock"].asBoolean,0.0).status)
        }
    }
    @Test fun lifecycleFaultsAndBoundedBuffer() {
        val b=ImuBuffer(3); val lease=b.start(); assertEquals(lease,b.start())
        for(i in 0..7) assertTrue(b.append(sample(i*.02),lease))
        assertEquals(3,b.snapshot().size); assertEquals(5,b.overflow)
        assertFalse(b.append(sample(.14),lease)); assertFalse(b.append(sample(.01),lease)); assertTrue(b.snapshot().isEmpty())
        assertFalse(b.append(sample(.2),lease)); b.stop(); val next=b.start()
        assertFalse(b.append(sample(Double.NaN),next)); assertFalse(b.append(sample(Double.POSITIVE_INFINITY),next))
        assertFalse(b.append(sample(.3),lease)); val recovered=b.start()
        assertTrue(b.append(sample(.3),recovered)); b.stop()
        assertEquals("UNAVAILABLE",b.at(.3,"SIM",true,0.0).status)
        repeat(100) { i -> val epoch=b.start(); assertEquals(epoch,b.start()); assertTrue(b.append(sample(i.toDouble()),epoch)); b.stop() }
    }
}
