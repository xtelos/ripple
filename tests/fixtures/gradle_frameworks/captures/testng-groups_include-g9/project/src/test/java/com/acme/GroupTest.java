package com.acme;

import org.testng.annotations.*;
import org.testng.SkipException;
import static org.testng.Assert.*;

public class GroupTest {
  @Test(groups = "fast") public void quick() { }
  @Test(groups = "slow") public void slowOne() { fail("slow fails"); }
  @Test public void nogroup() { }
}
