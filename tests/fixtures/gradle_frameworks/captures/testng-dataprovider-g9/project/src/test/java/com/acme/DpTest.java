package com.acme;

import org.testng.annotations.*;
import org.testng.SkipException;
import static org.testng.Assert.*;

public class DpTest {
  @DataProvider public Object[][] rows() { return new Object[][] {{1, 2, 3}, {2, 3, 5}, {5, 5, 10}}; }
  @Test(dataProvider = "rows") public void sum(int a, int b, int c) { assertEquals(a + b, c); }
  @Test public void plain() { }
}
