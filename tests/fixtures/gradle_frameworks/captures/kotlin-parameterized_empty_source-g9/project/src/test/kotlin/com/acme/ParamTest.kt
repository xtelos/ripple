package com.acme;

import org.junit.jupiter.api.*
import org.junit.jupiter.api.Test
import org.junit.jupiter.params.ParameterizedTest
import org.junit.jupiter.params.provider.*
import kotlin.test.*

class ParamTest {
  @ParameterizedTest @MethodSource("none") fun positive(n: Int) { fail("never") }
  companion object { @JvmStatic fun none(): List<Int> = emptyList() }
}
