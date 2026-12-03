package com.acme;

import org.junit.jupiter.api.*
import org.junit.jupiter.api.Test
import org.junit.jupiter.params.ParameterizedTest
import org.junit.jupiter.params.provider.*
import kotlin.test.*

class SpacesTest {
  @Test fun `adds items to the cart`() { assertEquals(2, 1 + 1) }
  @Test fun `rejects negative quantity`() { assertTrue(true) }
  @Test fun `fails when asked`() { assertEquals(1, 2) }
}
