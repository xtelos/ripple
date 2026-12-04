package com.acme;
import org.testng.*; import org.testng.annotations.*;
public class DTest { @Test public void s() throws Exception { if (Flaky.n("s") == 1) Assert.fail("f"); } @Test(dependsOnMethods="s") public void d() { } @Test public void ok() { } }