package com.acme;

import org.testng.annotations.*;
import org.testng.SkipException;
import static org.testng.Assert.*;

public class DepTest {
  @Test public void first() { fail("first fails"); }
  @Test(dependsOnMethods = "first") public void second() { }
  @Test public void solo() { }
}
