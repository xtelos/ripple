package com.acme;
import org.junit.jupiter.api.*; import org.junit.jupiter.params.*; import org.junit.jupiter.params.provider.*; import static org.junit.jupiter.api.Assertions.*;
class ATest { @Test void flaky() throws Exception { if (Flaky.n("f") == 1) fail("first"); } }