package com.acme;

import spock.lang.*

class PendSpec extends Specification {
  @PendingFeature def 'already works'() { expect: true }
  def 'on'() { expect: true }
}
