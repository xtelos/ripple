package com.acme;

import spock.lang.*

class BadSpec extends Specification {
  def 'good one'() { expect: true }
  def 'bad one'() { expect: 1 == 2 }
}
