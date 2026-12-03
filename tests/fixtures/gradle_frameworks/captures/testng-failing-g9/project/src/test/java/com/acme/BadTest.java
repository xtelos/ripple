package com.acme;

import org.testng.annotations.*;
import org.testng.SkipException;
import static org.testng.Assert.*;

public class BadTest {
  @Test public void good() { }
  @Test public void bad() { assertEquals(1, 2); }
}
