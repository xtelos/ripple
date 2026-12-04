package com.acme;
import org.junit.jupiter.api.*; import org.junit.jupiter.params.*; import org.junit.jupiter.params.provider.*; import static org.junit.jupiter.api.Assertions.*;
@TestMethodOrder(MethodOrderer.MethodName.class) class ATest { @Test void a() throws Exception { if (Flaky.n("a") == 1) fail("first"); } @Test void b() throws Exception { if (Flaky.n("b") == 2) fail("second"); } }