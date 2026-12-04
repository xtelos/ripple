package com.acme;
import org.junit.jupiter.api.*; import org.junit.jupiter.params.*; import org.junit.jupiter.params.provider.*; import static org.junit.jupiter.api.Assertions.*;
class ATest { @ParameterizedTest @ValueSource(ints={1,2}) void p(int i) throws Exception { if (Flaky.n("p" + i) <= i) fail("flaky"); } }