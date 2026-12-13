"""Experiment-local trusted endpoints for the fixed Mock Worker and built-in Skill."""
from dataclasses import dataclass, field
import secrets

from p2a.contracts import Rejected, request


class UnknownSender(Rejected):
    pass


@dataclass(frozen=True)
class RoleSession:
    role: str
    public_id: str = field(default_factory=lambda: secrets.token_hex(16))
    credential: str = field(default_factory=lambda: secrets.token_hex(32), repr=False)

    def authenticate(self, token):
        if (type(token) is not str or not token.isascii()
                or not secrets.compare_digest(token, self.credential)):
            raise UnknownSender('unverified_sender')


class LocalAddSkill:
    """The trusted in-process Skill issues a fresh call on its own private session."""
    def __init__(self, session):
        self.session = session

    def invocation(self, experiment_id, seq, operands):
        return {'experiment_id': experiment_id, 'seq': seq, 'actor': 'skill',
                'op': 'skill.add', 'payload': operands, 'credential': self.session.credential}


class RoleBroker:
    def __init__(self, pipe_role):
        if pipe_role not in ('agent', 'skill'):
            raise UnknownSender('unverified_sender')
        self.sessions = {role: RoleSession(role) for role in ('agent', 'skill')}
        self.pipe = self.sessions[pipe_role]
        self.local_add = LocalAddSkill(self.sessions['skill']) if pipe_role == 'agent' else None

    def registration(self):
        return {'pipe_role': self.pipe.role,
                'sessions': {role: session.public_id for role, session in self.sessions.items()}}

    def receive(self, packet):
        """Only called for bytes read from this broker's dedicated Worker pipe."""
        if type(packet) is not dict:
            raise UnknownSender('unverified_sender')
        wire = dict(packet)
        self.pipe.authenticate(wire.pop('credential', None))
        invoke = wire.pop('invoke', None)
        message = request(wire)
        claimed = message['actor']
        session = self.pipe
        origin = 'pipe'
        if invoke is not None:
            # The Agent can call one registered Skill. It cannot select another
            # identity, supply a Skill credential, or delegate an arbitrary op.
            if (session.role != 'agent' or invoke != 'skill.add'
                    or message['op'] != 'skill.add' or claimed != 'skill'):
                raise Rejected('invalid_skill_invocation')
            session = self.sessions['skill']
            origin = 'local_add'
            local = self.local_add.invocation(message['experiment_id'], message['seq'], message['payload'])
            session.authenticate(local.pop('credential', None))
            message = request(local)
        # The policy and audit consume the endpoint identity. Preserve the claim
        # separately for validating mismatched declarations and their denials.
        authenticated = {**message, 'actor': session.role}
        binding = {'session': session.public_id, 'caller_session': self.pipe.public_id,
                   'origin': origin, 'claimed': claimed,
                   'seq': message['seq']}
        return authenticated, binding
