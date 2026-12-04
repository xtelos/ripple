package com.acme;
import org.junit.jupiter.api.*; import org.junit.jupiter.params.*; import org.junit.jupiter.params.provider.*; import static org.junit.jupiter.api.Assertions.*;
class ATest { @ParameterizedTest @ValueSource(ints={1,2,3}) void p(int i) throws Exception { int n = Flaky.n("p" + i); if (i == 1 && n == 1) fail("r1"); if (i == 2 && n == 2) fail("r2"); } }