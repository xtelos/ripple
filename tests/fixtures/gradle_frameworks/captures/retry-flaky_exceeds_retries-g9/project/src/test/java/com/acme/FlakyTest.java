package com.acme;

import org.junit.jupiter.api.*;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.*;
import static org.junit.jupiter.api.Assertions.*;
import java.nio.file.*;

public class FlakyTest {
  @Test void flaky() throws Exception { if (Flaky.firstAttempt("f1") || Flaky.firstAttempt("f2") || Flaky.firstAttempt("f3")) { fail("early attempt"); } }
}
