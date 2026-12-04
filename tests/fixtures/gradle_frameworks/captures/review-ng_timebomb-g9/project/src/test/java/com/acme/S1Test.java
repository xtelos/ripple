package com.acme;
import org.testng.*; import org.testng.annotations.*;
public class S1Test { @Test public void s() { throw new org.testng.TimeBombSkipException("later", "2999/01/01"); } @Test public void ok() { } }