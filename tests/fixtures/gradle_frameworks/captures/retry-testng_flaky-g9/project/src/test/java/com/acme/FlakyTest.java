package com.acme;

import org.testng.annotations.*;
import static org.testng.Assert.*;

public class FlakyTest {
  @Test public void flaky() throws Exception { if (Flaky.firstAttempt("flaky")) { fail("first attempt"); } }
  @Test public void steady() { }
}
