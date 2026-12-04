package com.acme;

import org.junit.jupiter.api.*
import org.junit.jupiter.api.Test
import org.junit.jupiter.params.ParameterizedTest
import org.junit.jupiter.params.provider.*
import kotlin.test.*

class BadTest {
  @Test fun good() { }
  @Test fun bad() { assertEquals(1, 2) }
}
