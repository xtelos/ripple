package com.acme;

import org.testng.annotations.*;
import org.testng.SkipException;
import static org.testng.Assert.*;

public class OtherTest {
  @Test public void x() { assertTrue(true); }
  @Test public void y() { }
}
