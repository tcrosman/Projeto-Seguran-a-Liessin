from typing import Optional, Dict, List
import re

class UserSchema:
    """Schema para validação e serialização de usuários"""

    # Tokens previsíveis recusados: palavras comuns, nomes da escola/sistema e
    # sequências óbvias. Checagem local, sem nenhuma consulta externa.
    _COMMON_SUBSTRINGS = (
        'senha', 'password', 'passwd', 'secureedu', 'liessin', 'escola', 'colegio',
        'admin', 'qwerty', 'master', 'login', 'aluno', 'portaria', 'diretor',
        '123456', '12345678', '123123', '000000', '111111', 'abc123', 'iloveyou',
    )

    @staticmethod
    def _check_password_strength(password: str) -> Optional[str]:
        """Retorna mensagem de erro se a senha não atende à política, ou None se válida."""
        if len(password) < 12:
            return 'Senha deve ter no mínimo 12 caracteres'
        if not re.search(r'[A-Z]', password):
            return 'Senha deve conter ao menos uma letra maiúscula'
        if not re.search(r'[a-z]', password):
            return 'Senha deve conter ao menos uma letra minúscula'
        if not re.search(r'[0-9]', password):
            return 'Senha deve conter ao menos um número'
        if not re.search(r'[!@#$%^&*()\-_=+\[\]{};:\'",.<>/?\\|`~]', password):
            return 'Senha deve conter ao menos um caractere especial (@, !, #, etc.)'
        lowered = password.lower()
        if any(bad in lowered for bad in UserSchema._COMMON_SUBSTRINGS):
            return 'Senha muito previsível: evite palavras comuns, sequências e nomes da escola'
        return None

    @staticmethod
    def validate(data: dict, is_update: bool = False) -> tuple[bool, Optional[str], dict]:
        """Valida dados de um usuário"""
        errors = []
        validated = {}
        
        # Username
        username = data.get('username', '').strip()
        if not is_update or username:
            if not username:
                errors.append('Nome de usuário é obrigatório')
            elif len(username) < 3:
                errors.append('Nome de usuário deve ter no mínimo 3 caracteres')
            elif not re.match(r'^[a-zA-Z0-9_]+$', username):
                errors.append('Nome de usuário deve conter apenas letras, números e underscore')
            else:
                validated['username'] = username
        
        # Senha
        password = data.get('password', '')
        if not is_update or password:
            if not password:
                errors.append('Senha é obrigatória')
            else:
                err = UserSchema._check_password_strength(password)
                if err:
                    errors.append(err)
                else:
                    validated['password'] = password
        
        # Role — LGPD Art. 46 (💻 App obligation): vigia is a restricted role for guards
        role = data.get('role', 'basico')
        if role not in ['admin', 'basico', 'vigia']:
            errors.append('Tipo deve ser "admin", "basico" ou "vigia"')
        else:
            validated['role'] = role
        
        # Email
        email = data.get('email', '').strip().lower()
        if email:
            if '@' not in email or '.' not in email:
                errors.append('Email inválido')
            else:
                validated['email'] = email
        else:
            validated['email'] = ''
        
        if errors:
            return False, '; '.join(errors), {}
        
        return True, None, validated
    
    @staticmethod
    def validate_password_reset(new_password: str, confirm_password: str) -> tuple[bool, Optional[str]]:
        """Valida redefinição de senha"""
        err = UserSchema._check_password_strength(new_password)
        if err:
            return False, err

        if new_password != confirm_password:
            return False, 'As senhas não coincidem'

        return True, None
    
    @staticmethod
    def serialize(user: dict, include_email: bool = True) -> dict:
        """Serializa um usuário para JSON (sem senha)"""
        result = {
            'id': user.get('id'),
            'username': user.get('username'),
            'role': user.get('role')
        }
        
        if include_email:
            result['email'] = user.get('email')
        
        return result
    
    @staticmethod
    def serialize_list(users: list, include_email: bool = True) -> list:
        """Serializa uma lista de usuários"""
        return [UserSchema.serialize(u, include_email) for u in users]