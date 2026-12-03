package com.acme;

import spock.lang.*

class WhereSpec extends Specification {
  def 'sum'() {
    expect: a + b == c
    where:
    a | b | c
    1 | 2 | 3
    2 | 3 | 5
    5 | 5 | 10
  }
  def 'plain'() { expect: true }
}
