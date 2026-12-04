package com.acme;

import spock.lang.*

class WhereSpec extends Specification {
  @Rollup def 'sum'() {
    expect: a + b == c
    where:
    a | b | c
    1 | 2 | 3
    2 | 3 | 6
  }
}
