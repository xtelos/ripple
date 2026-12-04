package com.acme
import spock.lang.*
class ASpec extends Specification { @Unroll("same") def "p"() { expect: Flaky.n("t" + i) > (i == 1 ? 1 : 0)
 where: i << [1, 2] } }