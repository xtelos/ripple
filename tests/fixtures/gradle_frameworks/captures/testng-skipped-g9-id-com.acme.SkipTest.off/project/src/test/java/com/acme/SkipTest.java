package com.acme;

import org.testng.annotations.*;
import org.testng.SkipException;
import static org.testng.Assert.*;

public class SkipTest {
  @Test(enabled = false) public void off() { }
  @Test public void bails() { throw new SkipException("nope"); }
  @Test public void on() { }
}
