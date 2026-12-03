package com.acme;

import org.junit.jupiter.api.Test
import kotlin.test.fail

class FlakyTest {
  @Test fun `flaky with spaces`() { if (Flaky.firstAttempt("flaky")) fail("first attempt") }
  @Test fun steady() { }
}
