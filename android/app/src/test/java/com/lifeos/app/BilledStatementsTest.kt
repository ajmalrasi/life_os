package com.lifeos.app

import com.lifeos.app.domain.model.CardStatement
import com.lifeos.app.presentation.money.awaitingPayment
import com.lifeos.app.presentation.money.billedStatements
import com.lifeos.app.domain.repository.MoneyRepository
import com.lifeos.app.domain.repository.SettingsRepository
import com.lifeos.app.presentation.money.MoneyViewModel
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import java.math.BigDecimal
import java.time.Instant
import java.time.LocalDate

@OptIn(kotlinx.coroutines.ExperimentalCoroutinesApi::class)
class BilledStatementsTest {
    @get:Rule
    val mainDispatcherRule = MainDispatcherRule()

    @Test
    fun batchSkipsIneligibleCardsAndRetriesOnlyFailedUpdates() = runTest {
        val first = bill.copy(id = 11, cardLast4 = "1111", dueDate = LocalDate.MAX, totalDue = BigDecimal.TEN)
        val second = first.copy(id = 12, cardLast4 = "2222")
        val third = first.copy(id = 13, cardLast4 = "3333")
        val paid = first.copy(id = 14, cardLast4 = "4444", paidAt = Instant.EPOCH)
        val repo = mockk<MoneyRepository>(relaxed = true)
        val settings = mockk<SettingsRepository>()
        every { settings.lastSyncAt } returns flowOf(null)
        every { repo.observeTransactions(any()) } returns flowOf(emptyList())
        every { repo.observeStatements(any()) } returns flowOf(listOf(bill, first, second, third, paid))
        every { repo.observeCurrentCardCycles() } returns flowOf(emptyList())
        every { repo.observeBudgets() } returns flowOf(emptyList())
        coEvery { repo.analysis(any()) } throws java.io.IOException()
        coEvery { repo.updateStatementPaid(first.id, true) } throws java.io.IOException()
        coEvery { repo.updateStatementPaid(second.id, true) } returns second.copy(paidAt = Instant.EPOCH)
        val vm = MoneyViewModel(repo, settings, mockk())
        advanceUntilIdle()
        vm.selectBills(setOf(bill.id, first.id, second.id, paid.id))
        vm.markSelectedPaid()
        vm.markSelectedPaid()
        advanceUntilIdle()
        assertEquals(setOf(first.id), vm.state.value.billSelection?.ids)
        assertEquals(1, vm.state.value.billsMarkedPaid)
        coEvery { repo.updateStatementPaid(first.id, true) } returns first.copy(paidAt = Instant.EPOCH)
        vm.markSelectedPaid()
        advanceUntilIdle()
        assertEquals(null, vm.state.value.billSelection)
        coVerify(exactly = 1) { repo.updateStatementPaid(second.id, true) }
        coVerify(exactly = 2) { repo.updateStatementPaid(first.id, true) }
        coVerify(exactly = 0) { repo.updateStatementPaid(bill.id, any()) }
        coVerify(exactly = 0) { repo.updateStatementPaid(third.id, any()) }
        coVerify(exactly = 0) { repo.updateStatementPaid(paid.id, any()) }
    }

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
