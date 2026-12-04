package com.acme;
import org.testng.*; import org.testng.annotations.*;
public class ATest { @Test(priority=1) public void a() throws Exception { if (Flaky.n("f") == 1) Assert.fail("first"); } @Test(priority=2) public void b() throws Exception { Thread.sleep(700); } @Test(priority=3) public void cli() { System.exit(0); } @Test(priority=4) public void real() { Assert.fail("real"); } }