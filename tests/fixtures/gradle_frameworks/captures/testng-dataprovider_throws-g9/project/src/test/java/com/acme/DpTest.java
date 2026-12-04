package com.acme;

import org.testng.annotations.*;
import org.testng.SkipException;
import static org.testng.Assert.*;

public class DpTest {
  @DataProvider public Object[][] rows() { throw new RuntimeException("provider broke"); }
  @Test(dataProvider = "rows") public void sum(int a, int b, int c) { }
}
