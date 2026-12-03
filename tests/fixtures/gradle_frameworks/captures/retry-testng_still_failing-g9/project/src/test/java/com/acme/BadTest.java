package com.acme;

import org.testng.annotations.*;
import static org.testng.Assert.*;

public class BadTest {
  @Test public void bad() { fail("always"); }
  @Test public void good() { }
}
