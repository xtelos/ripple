package com.acme;
import org.testng.*; import org.testng.annotations.*;
public class FlakyTest { public static class RA implements IRetryAnalyzer { int c; public boolean retry(ITestResult r) { return c++ < 2; } }
 @Test(retryAnalyzer = RA.class) public void flaky() throws Exception { if (Flaky.n("f") == 1) throw new AssertionError("first"); } @Test public void ok() { } }