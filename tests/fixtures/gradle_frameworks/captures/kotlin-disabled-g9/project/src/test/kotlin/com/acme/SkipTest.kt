package com.acme;

import org.junit.jupiter.api.*
import org.junit.jupiter.api.Test
import org.junit.jupiter.params.ParameterizedTest
import org.junit.jupiter.params.provider.*
import kotlin.test.*

class SkipTest {
  @Test @Disabled fun off() { fail("never") }
  @Test fun assumed() { Assumptions.assumeTrue(false) }
  @Test fun on() { }
}
