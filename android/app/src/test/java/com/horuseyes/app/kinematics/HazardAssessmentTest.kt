package com.horuseyes.app.kinematics
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Test
class HazardAssessmentTest {
 @Test fun sharedPolicy() {
  val root=javaClass.getResourceAsStream("/he007_hazard_cases.json")!!.bufferedReader().use { JsonParser.parseReader(it).asJsonObject }
  for(row in root.getAsJsonArray("cases")) {
   val c=row.asJsonObject
   val d=if(c["distance_cm"].isJsonNull) Float.NaN else c["distance_cm"].asFloat
   val t=if(c["closing_time_s"].isJsonNull) Float.NaN else if(c["closing_time_s"].asString=="INF") Float.POSITIVE_INFINITY else c["closing_time_s"].asFloat
   assertEquals(c.toString(),c["expected"].asString,HazardPolicy.classify(d,t,c["type"].asString))
  }
 }
}
