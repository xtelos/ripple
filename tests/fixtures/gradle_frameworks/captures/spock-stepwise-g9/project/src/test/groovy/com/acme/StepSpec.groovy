package com.acme;

import spock.lang.*

@Stepwise
class StepSpec extends Specification {
  def 'one'() { expect: true }
  def 'two'() { expect: false }
  def 'three'() { expect: true }
}
