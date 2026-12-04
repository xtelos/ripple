package com.acme;
import org.testng.*; import org.testng.annotations.*;
public class FlakyTest { @Test public void flaky() throws Exception { if (Flaky.n("f") == 1) throw new AssertionError("first"); } }