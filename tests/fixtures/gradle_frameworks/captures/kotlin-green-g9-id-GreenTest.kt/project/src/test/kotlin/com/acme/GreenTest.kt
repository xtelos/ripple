package com.acme;

import org.junit.jupiter.api.*
import org.junit.jupiter.api.Test
import org.junit.jupiter.params.ParameterizedTest
import org.junit.jupiter.params.provider.*
import kotlin.test.*

class GreenTest {
  @Test fun a() { assertEquals(2, 1 + 1) }
  @Test fun b() { assertTrue(true) }
  @Test fun c() { }
}
