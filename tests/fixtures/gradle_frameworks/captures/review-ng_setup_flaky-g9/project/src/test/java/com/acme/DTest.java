package com.acme;
import org.testng.*; import org.testng.annotations.*;
public class DTest { @BeforeMethod public void bm() throws Exception { if (Flaky.n("s") == 1) throw new RuntimeException("f"); } @Test public void a() { } @Test public void b() { } }