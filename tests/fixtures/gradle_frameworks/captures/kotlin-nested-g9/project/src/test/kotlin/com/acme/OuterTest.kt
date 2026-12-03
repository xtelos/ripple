package com.acme;

import org.junit.jupiter.api.*
import org.junit.jupiter.api.Test
import org.junit.jupiter.params.ParameterizedTest
import org.junit.jupiter.params.provider.*
import kotlin.test.*

class OuterTest {
  @Test fun outer() { }
  @Nested inner class Inner {
    @Test fun innerOne() { }
    @Test fun innerFails() { assertEquals(1, 2) }
  }
}
