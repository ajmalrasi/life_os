package com.lifeos.app

import com.lifeos.app.domain.model.CardStatement
import com.lifeos.app.presentation.money.awaitingPayment
import com.lifeos.app.presentation.money.billedStatements
import org.junit.Assert.assertEquals
import org.junit.Test
import java.math.BigDecimal
import java.time.Instant
import java.time.LocalDate

class BilledStatementsTest {
    private val today = LocalDate.of(2027, 1, 1)
    private val bill = CardStatement(
        id = 1, bank = "axis", cardLabel = "Privilege", cardLast4 = "1234",
        statementDate = today.minusDays(20), periodStart = null, periodEnd = null,
        dueDate = today.minusDays(1), totalDue = BigDecimal("0.00"), minDue = null,
        totalSpend = BigDecimal.ZERO, paidAt = null, status = "overdue", detailsStatus = "ready",
        detailsParserVersion = 2, detailsParsedAt = null,
    )

    @Test
    fun zeroAndPaidCardsStayVisibleWithoutRevivingOlderDues() {
        val older = bill.copy(id = 2, statementDate = today.minusDays(51), totalDue = BigDecimal.TEN)
        val due = bill.copy(id = 3, cardLast4 = "1111", dueDate = today, totalDue = BigDecimal("240.10"))
        val paid = due.copy(id = 4, cardLast4 = "2222", paidAt = Instant.EPOCH)
        val expired = due.copy(id = 5, cardLast4 = "3333", dueDate = today.minusDays(2))
        val cards = billedStatements(listOf(bill, older, due, paid, expired), today)
        assertEquals(listOf(bill, due, paid), cards)
        assertEquals(listOf(due), cards.filter { it.awaitingPayment() })
    }
}
