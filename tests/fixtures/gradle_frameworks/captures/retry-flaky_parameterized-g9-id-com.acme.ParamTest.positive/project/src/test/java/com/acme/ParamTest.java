package com.acme;

import org.junit.jupiter.api.*;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.*;
import static org.junit.jupiter.api.Assertions.*;
import java.nio.file.*;

public class ParamTest {
  @ParameterizedTest @ValueSource(ints = {1, 2, 3}) void positive(int n) throws Exception { if (n == 2 && Flaky.firstAttempt("p2")) { fail("row 2 first attempt"); } }
}
