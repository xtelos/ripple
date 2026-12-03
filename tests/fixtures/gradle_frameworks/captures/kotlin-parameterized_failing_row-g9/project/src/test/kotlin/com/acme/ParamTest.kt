package com.acme;

import org.junit.jupiter.api.*
import org.junit.jupiter.api.Test
import org.junit.jupiter.params.ParameterizedTest
import org.junit.jupiter.params.provider.*
import kotlin.test.*

class ParamTest {
  @ParameterizedTest @ValueSource(ints = [1, -2, 3]) fun positive(n: Int) { assertTrue(n > 0) }
}
