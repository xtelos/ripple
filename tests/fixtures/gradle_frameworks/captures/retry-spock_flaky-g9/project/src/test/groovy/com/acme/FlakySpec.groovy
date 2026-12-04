package com.acme;

import spock.lang.*

class FlakySpec extends Specification {
  def 'flaky'() { expect: !Flaky.firstAttempt('flaky') }
  def 'steady'() { expect: true }
}
