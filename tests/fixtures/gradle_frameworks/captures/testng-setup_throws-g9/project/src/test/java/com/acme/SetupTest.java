package com.acme;

import org.testng.annotations.*;
import org.testng.SkipException;
import static org.testng.Assert.*;

public class SetupTest {
  @BeforeClass public void setUp() { throw new RuntimeException("setup broke"); }
  @Test public void a() { }
  @Test public void b() { }
}
