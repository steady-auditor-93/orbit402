//! Orbit402 — x402 agent-payment gateway contract for Stellar / Soroban.
//!
//! Orbit402 lets API providers sell per-call access to autonomous AI agents
//! with HTTP-402 semantics, settled on Stellar:
//!
//! * Providers register a service with a per-call price and an optional
//!   revenue split (basis points, settled atomically in one transaction).
//! * A human owner *delegates* a bounded spending budget to an agent key:
//!   a daily cap, a per-call cap, and an expiry ledger. The agent can pay
//!   for API calls on its own, but can never exceed the delegation — this
//!   is the smart-account delegation pattern applied to agent payments.
//! * `pay` enforces the delegation, moves the token to the split
//!   recipients, stores a receipt, and emits an event the off-chain
//!   gateway uses to release the paid API response.
//!
//! The companion Python gateway (`gateway/`) implements the HTTP 402
//! handshake: unpaid request -> `402` + payment instructions -> agent pays
//! (contract `pay` or a classic Stellar payment carrying the request
//! nonce as memo) -> gateway verifies on Horizon -> paid response +
//! signed receipt.

#![no_std]

use soroban_sdk::{
    contract, contracterror, contractimpl, contracttype, symbol_short, token, Address, Env,
    Symbol, Vec,
};

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

#[derive(Clone)]
#[contracttype]
pub struct Service {
    pub provider: Address,
    pub price: i128,
    pub token: Address,
    /// Revenue split: (recipient, basis points). Must sum to 10_000.
    /// Empty means 100% to `provider`.
    pub splits: Vec<(Address, u32)>,
    pub active: bool,
    pub total_calls: u64,
    pub total_earned: i128,
}

#[derive(Clone)]
#[contracttype]
pub struct Delegation {
    pub owner: Address,
    pub agent: Address,
    pub daily_cap: i128,
    pub per_call_cap: i128,
    pub expiry_ledger: u32,
    pub active: bool,
}

#[derive(Clone)]
#[contracttype]
pub struct Receipt {
    pub agent: Address,
    pub service: Symbol,
    pub amount: i128,
    pub nonce: u64,
    pub ledger: u32,
}

#[derive(Clone)]
#[contracttype]
pub enum DataKey {
    Admin,
    Service(Symbol),
    Delegation(Address), // keyed by agent
    /// Spent today, keyed by (agent, day) where day = ledger timestamp / 86400.
    Spent(Address, u64),
    Receipt(u64),
    ReceiptCount,
    UsedNonce(Address, u64),
}

#[contracterror]
#[derive(Copy, Clone, Debug, Eq, PartialEq, PartialOrd, Ord)]
#[repr(u32)]
pub enum Error {
    AlreadyInitialized = 1,
    NotInitialized = 2,
    ServiceNotFound = 3,
    ServiceInactive = 4,
    InvalidPrice = 5,
    InvalidSplit = 6,
    NoDelegation = 7,
    DelegationInactive = 8,
    DelegationExpired = 9,
    PerCallCapExceeded = 10,
    DailyCapExceeded = 11,
    NonceAlreadyUsed = 12,
    ReceiptNotFound = 13,
    InvalidCap = 14,
}

const DAY_SECONDS: u64 = 86_400;

// ---------------------------------------------------------------------------
// Contract
// ---------------------------------------------------------------------------

#[contract]
pub struct Orbit402;

#[contractimpl]
impl Orbit402 {
    /// One-time initialization with an admin (used only for pause control
    /// of service registration; payments never need the admin).
    pub fn init(env: Env, admin: Address) -> Result<(), Error> {
        if env.storage().instance().has(&DataKey::Admin) {
            return Err(Error::AlreadyInitialized);
        }
        env.storage().instance().set(&DataKey::Admin, &admin);
        env.storage()
            .instance()
            .set(&DataKey::ReceiptCount, &0u64);
        Ok(())
    }

    /// Register (or update) a paid API service. Caller must be the provider.
    pub fn register_service(
        env: Env,
        provider: Address,
        service_id: Symbol,
        price: i128,
        token_addr: Address,
        splits: Vec<(Address, u32)>,
    ) -> Result<(), Error> {
        provider.require_auth();
        if price <= 0 {
            return Err(Error::InvalidPrice);
        }
        Self::validate_splits(&splits)?;

        let key = DataKey::Service(service_id.clone());
        let (total_calls, total_earned) =
            match env.storage().persistent().get::<_, Service>(&key) {
                Some(existing) => (existing.total_calls, existing.total_earned),
                None => (0, 0),
            };

        let service = Service {
            provider: provider.clone(),
            price,
            token: token_addr,
            splits,
            active: true,
            total_calls,
            total_earned,
        };
        env.storage().persistent().set(&key, &service);
        env.events().publish(
            (symbol_short!("service"), service_id),
            (provider, price),
        );
        Ok(())
    }

    /// Deactivate a service so `pay` rejects new calls.
    pub fn deactivate_service(
        env: Env,
        provider: Address,
        service_id: Symbol,
    ) -> Result<(), Error> {
        provider.require_auth();
        let key = DataKey::Service(service_id);
        let mut service: Service = env
            .storage()
            .persistent()
            .get(&key)
            .ok_or(Error::ServiceNotFound)?;
        service.active = false;
        env.storage().persistent().set(&key, &service);
        Ok(())
    }

    /// Delegate a bounded spending budget from `owner` to `agent`.
    /// The agent may pay for services until `expiry_ledger`, spending at
    /// most `per_call_cap` per call and `daily_cap` per UTC day.
    pub fn delegate(
        env: Env,
        owner: Address,
        agent: Address,
        daily_cap: i128,
        per_call_cap: i128,
        expiry_ledger: u32,
    ) -> Result<(), Error> {
        owner.require_auth();
        if daily_cap <= 0 || per_call_cap <= 0 || per_call_cap > daily_cap {
            return Err(Error::InvalidCap);
        }
        if expiry_ledger <= env.ledger().sequence() {
            return Err(Error::DelegationExpired);
        }
        let delegation = Delegation {
            owner: owner.clone(),
            agent: agent.clone(),
            daily_cap,
            per_call_cap,
            expiry_ledger,
            active: true,
        };
        env.storage()
            .persistent()
            .set(&DataKey::Delegation(agent.clone()), &delegation);
        env.events()
            .publish((symbol_short!("delegate"), agent), (owner, daily_cap));
        Ok(())
    }

    /// Revoke an agent's delegation. Only the delegating owner may revoke.
    pub fn revoke(env: Env, owner: Address, agent: Address) -> Result<(), Error> {
        owner.require_auth();
        let key = DataKey::Delegation(agent);
        let mut delegation: Delegation = env
            .storage()
            .persistent()
            .get(&key)
            .ok_or(Error::NoDelegation)?;
        if delegation.owner != owner {
            return Err(Error::NoDelegation);
        }
        delegation.active = false;
        env.storage().persistent().set(&key, &delegation);
        Ok(())
    }

    /// Pay for one API call. Enforces the agent's delegation, settles the
    /// revenue split atomically, stores a receipt, and returns its id.
    /// `nonce` is the gateway-issued request nonce; replays are rejected.
    pub fn pay(
        env: Env,
        agent: Address,
        service_id: Symbol,
        nonce: u64,
    ) -> Result<u64, Error> {
        agent.require_auth();

        // --- service checks -------------------------------------------------
        let svc_key = DataKey::Service(service_id.clone());
        let mut service: Service = env
            .storage()
            .persistent()
            .get(&svc_key)
            .ok_or(Error::ServiceNotFound)?;
        if !service.active {
            return Err(Error::ServiceInactive);
        }

        // --- delegation checks ---------------------------------------------
        let delegation: Delegation = env
            .storage()
            .persistent()
            .get(&DataKey::Delegation(agent.clone()))
            .ok_or(Error::NoDelegation)?;
        if !delegation.active {
            return Err(Error::DelegationInactive);
        }
        if env.ledger().sequence() > delegation.expiry_ledger {
            return Err(Error::DelegationExpired);
        }
        if service.price > delegation.per_call_cap {
            return Err(Error::PerCallCapExceeded);
        }

        // --- replay + daily budget checks -----------------------------------
        let nonce_key = DataKey::UsedNonce(agent.clone(), nonce);
        if env.storage().persistent().has(&nonce_key) {
            return Err(Error::NonceAlreadyUsed);
        }
        let day = env.ledger().timestamp() / DAY_SECONDS;
        let spent_key = DataKey::Spent(agent.clone(), day);
        let spent_today: i128 = env.storage().persistent().get(&spent_key).unwrap_or(0);
        if spent_today + service.price > delegation.daily_cap {
            return Err(Error::DailyCapExceeded);
        }

        // --- settle split atomically ----------------------------------------
        let token_client = token::Client::new(&env, &service.token);
        if service.splits.is_empty() {
            token_client.transfer(&agent, &service.provider, &service.price);
        } else {
            let mut distributed: i128 = 0;
            let n = service.splits.len();
            for i in 0..n {
                let (recipient, bps) = service.splits.get(i).unwrap();
                // Last recipient takes the rounding remainder so the total
                // always equals the service price exactly.
                let amount = if i == n - 1 {
                    service.price - distributed
                } else {
                    service.price * (bps as i128) / 10_000
                };
                if amount > 0 {
                    token_client.transfer(&agent, &recipient, &amount);
                }
                distributed += amount;
            }
        }

        // --- bookkeeping ------------------------------------------------------
        env.storage().persistent().set(&nonce_key, &true);
        env.storage()
            .persistent()
            .set(&spent_key, &(spent_today + service.price));

        service.total_calls += 1;
        service.total_earned += service.price;
        env.storage().persistent().set(&svc_key, &service);

        let receipt_id: u64 = env
            .storage()
            .instance()
            .get(&DataKey::ReceiptCount)
            .unwrap_or(0)
            + 1;
        env.storage()
            .instance()
            .set(&DataKey::ReceiptCount, &receipt_id);
        let receipt = Receipt {
            agent: agent.clone(),
            service: service_id.clone(),
            amount: service.price,
            nonce,
            ledger: env.ledger().sequence(),
        };
        env.storage()
            .persistent()
            .set(&DataKey::Receipt(receipt_id), &receipt);

        env.events().publish(
            (symbol_short!("paid"), service_id),
            (agent, service.price, nonce, receipt_id),
        );
        Ok(receipt_id)
    }

    // --- read-only views ------------------------------------------------------

    pub fn get_service(env: Env, service_id: Symbol) -> Result<Service, Error> {
        env.storage()
            .persistent()
            .get(&DataKey::Service(service_id))
            .ok_or(Error::ServiceNotFound)
    }

    pub fn get_delegation(env: Env, agent: Address) -> Result<Delegation, Error> {
        env.storage()
            .persistent()
            .get(&DataKey::Delegation(agent))
            .ok_or(Error::NoDelegation)
    }

    pub fn spent_today(env: Env, agent: Address) -> i128 {
        let day = env.ledger().timestamp() / DAY_SECONDS;
        env.storage()
            .persistent()
            .get(&DataKey::Spent(agent, day))
            .unwrap_or(0)
    }

    pub fn get_receipt(env: Env, receipt_id: u64) -> Result<Receipt, Error> {
        env.storage()
            .persistent()
            .get(&DataKey::Receipt(receipt_id))
            .ok_or(Error::ReceiptNotFound)
    }

    // --- helpers ---------------------------------------------------------------

    fn validate_splits(splits: &Vec<(Address, u32)>) -> Result<(), Error> {
        if splits.is_empty() {
            return Ok(());
        }
        let mut total: u32 = 0;
        for (_, bps) in splits.iter() {
            if bps == 0 {
                return Err(Error::InvalidSplit);
            }
            total += bps;
        }
        if total != 10_000 {
            return Err(Error::InvalidSplit);
        }
        Ok(())
    }
}

#[cfg(test)]
mod test;
