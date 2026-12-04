package com.acme;

import spock.lang.*

class BadSpec extends Specification {
  def 'bad'() { expect: false }
}
