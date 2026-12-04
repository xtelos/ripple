package com.acme;

import org.junit.jupiter.api.*
import org.junit.jupiter.api.Test
import org.junit.jupiter.params.ParameterizedTest
import org.junit.jupiter.params.provider.*
import kotlin.test.*

class ParamTest {
  @ParameterizedTest @ValueSource(ints = [1, 2, 3]) fun positive(n: Int) { assertTrue(n > 0) }
  @ParameterizedTest @CsvSource("1,2,3", "2,3,5") fun sum(a: Int, b: Int, c: Int) { assertEquals(c, a + b) }
  @Test fun plain() { }
}
