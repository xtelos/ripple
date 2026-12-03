package com.acme;

import org.testng.annotations.*;
import org.testng.SkipException;
import static org.testng.Assert.*;

public class GreenTest {
  @Test public void a() { assertTrue(true); }
  @Test public void b() { assertEquals(2, 2); }
  @Test public void c() { }
}
