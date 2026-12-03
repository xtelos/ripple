package com.acme;

import org.junit.jupiter.api.*
import org.junit.jupiter.api.Test
import org.junit.jupiter.params.ParameterizedTest
import org.junit.jupiter.params.provider.*
import kotlin.test.*

class SetupTest {
  @BeforeEach fun setUp() { throw RuntimeException("setup broke") }
  @Test fun a() { }
}
