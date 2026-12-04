package com.acme;

import org.testng.annotations.*;
import org.testng.SkipException;
import static org.testng.Assert.*;

public class DepTest {
  @Test public void first() { throw new SkipException("skip first"); }
  @Test(dependsOnMethods = "first") public void second() { }
}
