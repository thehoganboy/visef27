package com.horuseyes.app.research

import com.google.gson.JsonParser
import org.junit.Test
import org.junit.Assert.*
import java.nio.file.Files
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

class PhysicalSessionTest {
    @Test fun sameFrameFixtureExport() {
        val parent=Files.createTempDirectory("HE009-ROUNDTRIP-").toFile()
        val store=PhysicalSession(parent,mapOf("kind" to "SYNTHETIC"))
        try {
            val key=store.reserve(mapOf("scene_id" to "SYNTHETIC"));val epoch=store.epoch();assertTrue(store.claim(key,1,epoch))
            val rgb=javaClass.getResourceAsStream("/fixtures/he009/synthetic-0/rgb.png")!!.readBytes()
            val text=javaClass.getResourceAsStream("/fixtures/he009/synthetic-0/evidence.json")!!.bufferedReader().readText()
            @Suppress("UNCHECKED_CAST")
            val metadata=com.google.gson.Gson().fromJson(text,Map::class.java) as Map<String,Any?>
            assertTrue(store.submit(key,1,epoch) {metadata to mapOf("rgb" to rgb)})
            val end=System.nanoTime()+TimeUnit.SECONDS.toNanos(5)
            while(store.busy() && System.nanoTime()<end) Thread.sleep(2)
            assertEquals(1,store.count())
            val target=System.getenv("HE009_EVIDENCE_DIR")?.let {java.io.File(it)} ?: parent
            val export=store.export(target)
            println("[HE009 Kotlin SYNTHETIC EXPORT] ${export.absolutePath}; actual writer + SHA-256, not physical capture")
        } finally {store.close()}
    }
    @Test fun sharedFaultCases() {
        val cases=javaClass.getResourceAsStream("/he009_capture_cases.json")!!.bufferedReader().use {JsonParser.parseReader(it).asJsonObject.getAsJsonArray("cases")}
        for(c in cases) {
            val parent=Files.createTempDirectory("HE009-SYNTHETIC-").toFile()
            val fail=java.util.concurrent.atomic.AtomicBoolean(false)
            val store=PhysicalSession(parent,mapOf("kind" to "SYNTHETIC")) {f,b->if(fail.get()) throw java.io.IOException("INJECTED_DISK_FULL_OR_PERMISSION");f.writeBytes(b)}
            val entered=CountDownLatch(1);val release=CountDownLatch(1)
            try {
                val key=store.reserve(mapOf("scene_id" to "synthetic"));val epoch=store.epoch()
                when(c.asString) {
                    "epoch_reject" -> {store.pause();assertFalse(store.claim(key,1,epoch))}
                    "pause_cancel" -> {store.pause();assertTrue(java.io.File(store.directory,"manifest.json").readText().contains("CANCELLED"))}
                    "new_session_unique" -> {val other=PhysicalSession(parent,mapOf("kind" to "SYNTHETIC"));assertNotEquals(store.id,other.id);other.close()}
                    else -> {
                        assertTrue(store.claim(key,1,epoch))
                        if(c.asString=="write_failure") fail.set(true)
                        val produce={
                            if(c.asString=="queue_bounded") {entered.countDown();check(release.await(3,TimeUnit.SECONDS))}
                            mapOf<String,Any?>("image" to mapOf("size" to listOf(64,48))) to mapOf("rgb" to byteArrayOf(1,2,3))
                        }
                        assertTrue(store.submit(key,1,epoch,produce))
                        if(c.asString=="duplicate_submission") assertFalse(store.submit(key,1,epoch,produce))
                        if(c.asString=="queue_bounded") {
                            assertTrue(entered.await(3,TimeUnit.SECONDS))
                            repeat(2) {i->val k=store.reserve(emptyMap());assertTrue(store.claim(k,i+2L,epoch));assertTrue(store.submit(k,i+2L,epoch,produce))}
                            try {store.reserve(emptyMap());org.junit.Assert.fail("Unbounded queue")} catch(_: IllegalStateException) {}
                            release.countDown()
                        }
                        val deadline=System.nanoTime()+TimeUnit.SECONDS.toNanos(5)
                        while(store.busy() && System.nanoTime()<deadline) Thread.sleep(2)
                        assertFalse(store.busy())
                        if(c.asString=="write_failure") {assertTrue(store.error.contains("INJECTED"));fail.set(false)}
                        else assertTrue(store.count()>0)
                    }
                }
                println("[HE009 Kotlin MOCK] ${c.asString} PASS; no native camera/ORT claim")
            } finally {release.countDown();store.close()}
        }
    }
}
