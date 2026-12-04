package com.acme;
import org.testng.*; import org.testng.annotations.*;
public class DpTest { @DataProvider public Object[][] p() { throw new RuntimeException("provider broke"); } @Test(dataProvider="p") public void sum(int a) { Assert.fail("never"); } }