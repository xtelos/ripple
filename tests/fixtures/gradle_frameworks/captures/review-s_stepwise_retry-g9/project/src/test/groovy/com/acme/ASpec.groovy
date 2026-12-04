package com.acme
import spock.lang.*
@Stepwise class ASpec extends Specification { def "one"() { expect: true }
 def "two"() { expect: Flaky.n("t") > 1 }
 def "three"() { expect: true } }